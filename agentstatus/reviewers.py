"""The poortwachter's reviewer order, for the superscript before the 5h meter.

The poortwachter (the code-review gate) asks its reviewers in a fixed order:
1 Ergo, 2 Codex, 3 Claude (the reserve). Its config file,
``~/.config/poortwachter/config.toml``, switches two of them: ``[ergo] aan``
(default off) and ``[claude] reserve`` (default on). Codex cannot be switched
off there.

A reviewer is *skipped* when the poortwachter really skips it now: switched
off in the config, or its row is missing or in error. A window at or above
100% does not skip it: the poortwachter does not look at budgets yet. The first reviewer in the order that is not
skipped is *active*: the one that would review now. Reviewers after it are on
*standby*. Agents without a reviewer role (Z.ai) get no rank.

Read-only: the config file is parsed with ``tomllib``; a missing or broken
file means the poortwachter's own defaults.
"""

from __future__ import annotations

import dataclasses

from .env import Env
from .model import AgentStatus

ORDER = ("ergo", "codex", "claude")
DEFAULT_SWITCHES = {"ergo": False, "codex": True, "claude": True}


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
    on["ergo"] = ergo.get("aan", False) is True
    on["claude"] = claude.get("reserve", True) is not False
    return on


def annotate(statuses: list[AgentStatus], env: Env) -> list[AgentStatus]:
    """The same rows with ``reviewer_rank`` / ``reviewer_state`` filled in."""
    on = switches(env)
    by_key = {s.key: s for s in statuses}
    states: dict[str, str] = {}
    active_found = False
    for key in ORDER:
        status = by_key.get(key)
        skipped = (
            not on.get(key, True)
            or status is None
            or status.availability == "error"
        )
        if skipped:
            states[key] = "skipped"
        elif not active_found:
            states[key] = "active"
            active_found = True
        else:
            states[key] = "standby"
    out = []
    for status in statuses:
        if status.key in states:
            status = dataclasses.replace(
                status,
                reviewer_rank=ORDER.index(status.key) + 1,
                reviewer_state=states[status.key],
            )
        out.append(status)
    return out
