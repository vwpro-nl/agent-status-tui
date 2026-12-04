"""The poortwachter's reviewer order, for the superscript before the 5h meter.

The poortwachter (the code-review gate) asks its reviewers in a fixed order:
1 Ergo, 2 Claude API, 3 Codex, 4 Z.ai, 5 Claude (Max, the last reserve): the
superscripts follow that order. Its config file,
``~/.config/poortwachter/config.toml``, switches four of them: ``[ergo] aan``
(default off), ``[claude_api] aan`` (default off), ``[zai] aan`` (default off)
and ``[claude] reserve`` (default on). Codex cannot be switched off there.
Claude API has no row of its own: its mark and spend (``²API 4/90``) go on the
Claude row, in a side column.

A reviewer is *skipped* when the poortwachter really skips it now: switched
off in the config, its row missing or in error, or out of budget by the rule
in ``budget.py`` (since the dynamic choice of 2026-12-03: the
poortwachter takes the first reviewer that is on, available and within
budget). The first reviewer in the order that is not skipped is *active*:
the one that would review now. Reviewers after it are on *standby*.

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
DEFAULT_SWITCHES = {"ergo": False, "claude_api": False, "codex": True, "zai": False, "claude": True}
SIDE_OF = {"claude_api": "claude"}     # a reviewer without a row -> the row that shows it


def switches(env: Env) -> dict[str, bool]:
    """Which reviewers are switched on in the poortwachter's config."""
    on = dict(DEFAULT_SWITCHES)
    path = env.poortwachter_config
    if path is None:
        return on
    try:
        import tomllib

        with open(path, "rb") as stream:
            conf = tomllib.load(stream)
    except (OSError, ValueError):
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
    for key in ORDER:
        within, why = budget.check(key, by_key.get(key), env, now, lim)
        if not on.get(key, True):
            state, why = "skipped", "uit"
        elif not within:
            state = "skipped"
        elif not active_found:
            state, active_found = "active", True
        else:
            state = "standby"
        out.append({"key": key, "naam": budget.NAMES[key], "rang": RANKS[key], "aan": on.get(key, True),
                    "budget": within, "reden": why, "staat": state})
    return out


def annotate(statuses: list[AgentStatus], env: Env, now: float | None = None) -> list[AgentStatus]:
    """The same rows with ``reviewer_rank`` / ``reviewer_state`` / ``reviewer_reason`` filled in."""
    now = time.time() if now is None else now
    states = {c["key"]: c for c in choice(statuses, env, now)}
    out = []
    for status in statuses:
        c = states.get(status.key)
        if c is not None and (c["aan"] or c["key"] != "zai"):     # Z.ai gets its 4 once it takes part
            status = dataclasses.replace(
                status, reviewer_rank=c["rang"], reviewer_state=c["staat"], reviewer_reason=c["reden"] or None,
            )
        for side, row in SIDE_OF.items():
            c = states.get(side)
            if row == status.key and c is not None and c["aan"]:     # shown once it takes part
                status = dataclasses.replace(
                    status, side_label=_side_label(side, env, now), side_rank=c["rang"], side_state=c["staat"],
                )
        out.append(status)
    return out


def _side_label(key: str, env: Env, now: float) -> str:
    from . import claude_api

    return claude_api.label(claude_api.cycle_spend(env, now), budget.limits(env)["claude_api_maand_usd"])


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
