"""The poortwachter's reviewer order, for the superscript before the 5h meter.

The poortwachter (the code-review gate) asks its reviewers in a fixed order:
1 Ergo, 2 Claude API, 3 Codex, 4 Z.ai, 5 Claude (Max, the last reserve): the
superscripts follow that order. Its config file,
``~/.config/poortwachter/config.toml``, switches four of them: ``[ergo] aan``
(default off), ``[claude_api] aan`` (default off), ``[zai] aan`` (default off)
and ``[claude] reserve`` (default on). Codex cannot be switched off there.
Claude API has no row of its own and is not drawn in the pane (its spend is in
``--keuze`` and in the poortwachter's overview).

A reviewer is *skipped* when the poortwachter really skips it now: switched
off in the config, its row missing or in error, or out of budget by the rule
in ``budget.py`` (since the dynamic choice of 2026-12-03: the
poortwachter takes the first reviewer that is on, available and within
budget). The first reviewer in the order that is not skipped is *active*:
the one that would review now. Reviewers after it are on *standby*.

The order itself has two modes, ``[keuze] volgorde_modus`` in the same
config (default ``"vast"``):

* ``"vast"``: the fixed order above;
* ``"rotatie"``: Ergo first, then Claude API, Codex and Z.ai in rotation --
  the one that has gone longest without a review first (from the ``keuze``
  of each line of the poortwachter's ``uitslagen.jsonl``; never reviewed
  counts as longest; a tie keeps the fixed order) -- and Claude last. The
  budget and switch rules are unchanged: who may not review is skipped.
  ``rotatie_tot = "YYYY-MM-DD"`` ends it: after that local date the mode is
  ``"vast"`` again.

The superscripts follow the order in force.

Read-only: the config file is parsed with ``tomllib``; a missing or broken
file means the poortwachter's own defaults.
"""

from __future__ import annotations

import dataclasses

import time

from . import budget
from .env import Env
from .model import AgentStatus

ORDER = ("ergo", "claude_api", "codex", "zai", "claude")
RANKS = {"ergo": 1, "claude_api": 2, "codex": 3, "zai": 4, "claude": 5}
ROTATION = ("claude_api", "codex", "zai")      # in rotation after Ergo; Claude stays the last reserve
MODES = ("vast", "rotatie")
DEFAULT_SWITCHES = {"ergo": False, "claude_api": False, "codex": True, "zai": False, "claude": True}
MAX_VERDICT_BYTES = 4_000_000


def _config(env: Env) -> dict | None:
    path = env.poortwachter_config
    if path is None:
        return None
    try:
        import tomllib

        with open(path, "rb") as stream:
            return tomllib.load(stream)
    except (OSError, ValueError):
        return None


def mode(env: Env, now: float | None = None) -> dict:
    """The order mode in force: ``{"modus", "ingesteld", "tot"}``. ``modus`` is
    ``"vast"`` or ``"rotatie"``; ``ingesteld`` what the config says; ``tot``
    the end date of the rotation (``None`` without one). An unknown mode, or
    a rotation past its end date (local time), means ``"vast"``."""
    now = time.time() if now is None else now
    conf = _config(env) or {}
    section = conf.get("keuze") if isinstance(conf.get("keuze"), dict) else {}
    wanted = section.get("volgorde_modus", "vast")
    wanted = wanted if wanted in MODES else "vast"
    until = section.get("rotatie_tot")
    if hasattr(until, "isoformat"):            # a TOML date
        until = until.isoformat()
    until = until if isinstance(until, str) and len(until) == 10 else None
    active = wanted
    if wanted == "rotatie" and until is not None and time.strftime("%Y-%m-%d", time.localtime(now)) > until:
        active = "vast"
    return {"modus": active, "ingesteld": wanted, "tot": until}


def last_reviews(env: Env) -> dict[str, float]:
    """``{key: time}`` of each reviewer's last review, from the ``keuze``
    (``door``) of the poortwachter's ``uitslagen.jsonl``."""
    path = env.poortwachter_verdicts
    if path is None:
        return {}
    try:
        with open(path, "rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - MAX_VERDICT_BYTES))
            data = stream.read()
    except OSError:
        return {}
    import json

    out: dict[str, float] = {}
    for raw in data.split(b"\n"):
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict) or not isinstance(entry.get("tijd"), (int, float)):
            continue
        keuze = entry.get("keuze")
        who = keuze.get("door") if isinstance(keuze, dict) else None
        if who in RANKS and entry["tijd"] > out.get(who, float("-inf")):
            out[who] = float(entry["tijd"])
    return out


def order(env: Env, now: float | None = None) -> tuple[str, ...]:
    """The reviewer order in force (see the module text)."""
    if mode(env, now)["modus"] != "rotatie":
        return ORDER
    last = last_reviews(env)
    turn = sorted(ROTATION, key=lambda k: (last.get(k, float("-inf")), ROTATION.index(k)))
    return ("ergo", *turn, "claude")


def switches(env: Env) -> dict[str, bool]:
    """Which reviewers are switched on in the poortwachter's config."""
    on = dict(DEFAULT_SWITCHES)
    conf = _config(env)
    if conf is None:
        return on
    ergo = conf.get("ergo") if isinstance(conf.get("ergo"), dict) else {}
    claude = conf.get("claude") if isinstance(conf.get("claude"), dict) else {}
    zai = conf.get("zai") if isinstance(conf.get("zai"), dict) else {}
    api = conf.get("claude_api") if isinstance(conf.get("claude_api"), dict) else {}
    on["ergo"] = ergo.get("aan", False) is True
    on["claude_api"] = api.get("aan", False) is True
    on["zai"] = zai.get("aan", False) is True
    on["claude"] = claude.get("reserve", True) is not False
    return on


def choice(statuses: list[AgentStatus], env: Env, now: float | None = None) -> list[dict]:
    """Per reviewer in the order: switched on, within budget, and why not.

    ``[{"key", "naam", "rang", "aan", "budget", "reden", "staat"}, …]``; the
    reason is short (``"5u-budget op"``) and empty when the reviewer can
    review. This is what ``agent-status-tui --keuze`` prints for the
    poortwachter."""
    now = time.time() if now is None else now
    on = switches(env)
    lim = budget.limits(env)
    by_key = {s.key: s for s in statuses}
    out, active_found = [], False
    for rank, key in enumerate(order(env, now), 1):
        within, why = budget.check(key, by_key.get(key), env, now, lim)
        if not on.get(key, True):
            state, why = "skipped", "uit"
        elif not within:
            state = "skipped"
        elif not active_found:
            state, active_found = "active", True
        else:
            state = "standby"
        out.append({"key": key, "naam": budget.NAMES[key], "rang": rank, "aan": on.get(key, True),
                    "budget": within, "reden": why, "staat": state})
    return out


def annotate(statuses: list[AgentStatus], env: Env, now: float | None = None) -> list[AgentStatus]:
    """The same rows with ``reviewer_rank`` / ``reviewer_state`` / ``reviewer_reason`` filled in."""
    states = {c["key"]: c for c in choice(statuses, env, now)}
    out = []
    for status in statuses:
        c = states.get(status.key)
        if c is not None and (c["aan"] or c["key"] != "zai"):     # Z.ai gets its 4 once it takes part
            status = dataclasses.replace(
                status, reviewer_rank=c["rang"], reviewer_state=c["staat"], reviewer_reason=c["reden"] or None,
            )
        out.append(status)
    return out


def last_review(env: Env) -> str | None:
    """Who reviewed last and why, for the title line: ``15:12 Z.ai – Ergo
    5u-budget op``. From the last line of the poortwachter's uitslagen.jsonl
    (its ``keuze`` text; an older line without one: the reviewer's name);
    ``None`` without a review. Only printable text is kept."""
    path = env.poortwachter_verdicts
    if path is None:
        return None
    try:
        with open(path, "rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - 65536))
            data = stream.read()
    except OSError:
        return None
    import json

    for raw in reversed(data.split(b"\n")):
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict) or not isinstance(entry.get("tijd"), (int, float)):
            continue
        text = entry.get("keuze_tekst") or entry.get("beoordeeld_door") or entry.get("uitslag")
        if not isinstance(text, str) or not text:
            continue
        text = "".join(c for c in text if c.isprintable())[:120]
        return f"{time.strftime('%H:%M', time.localtime(entry['tijd']))} {text}"
    return None
