"""The poortwachter's budget rule: may a reviewer review now, judged by its row.

The poortwachter (the code-review gate) asks its reviewers in the order in
force (``reviewers.order``: fixed or in rotation) and takes, per review, the first one that is switched on,
available *and* within budget. This module is the one place that rule lives:
the dashboard dims a reviewer's superscript with it, and the poortwachter asks
for it through ``agent-status-tui --keuze`` (the same rows, so the same
figures as the dashboard).

Within budget means, with the thresholds of the ``[budget]`` section of the
poortwachter's ``config.toml`` (defaults in :data:`DEFAULTS`):

* figures known and fresh: a row that is missing, in error, or older than
  ``max_leeftijd_min`` minutes (a cached row) is "out", as is a window
  without a percentage;
* 5-hour use below ``vijf_uur_max`` percent;
* weekly use not above the pace: used% <= the elapsed share of the week +
  ``week_marge``. A rolling window without a reset instant (Ergo's) counts
  as fully elapsed, so its pace is 100%;
* Z.ai: also weekly use at most ``zai_week_max`` percent (the rest is kept
  for Hermes);
* Ergo: only its own dollars count, from ``ergo-gebruik.jsonl``: its
  5-hour window (a share of its fixed 5h budget ``ergo_vijf_uur_usd``, see
  ``adapters/ergo.py``) below
  ``ergo_vijf_uur_max`` percent (100: its own budget, not a provider's hard
  limit, so the 85% of the others does not apply), the spend of the calendar day below
  ``ergo_dag_usd`` and that of the calendar month below ``ergo_maand_usd``
  (local time). Its week window is information only, and the freshness rule
  does not apply (the log is read directly);
* Claude API (the Messages API on the Max plan's monthly API credit; no row
  of its own, see ``claude_api.py``): only its own dollars count, from
  ``claude-api-gebruik.jsonl``: the spend of the credit cycle (from the 30th)
  below ``claude_api_maand_usd`` and that of the calendar day below
  ``claude_api_dag_usd``.

Read-only: the config file is parsed with ``tomllib``; a missing or broken
file or value means the defaults.
"""

from __future__ import annotations

import time

from .env import Env
from .model import WEEK_MINUTES, AgentStatus

DEFAULTS = {
    "vijf_uur_max": 85.0,      # percent: 5-hour use must stay below this
    "week_marge": 10.0,        # percentage points above the week's pace
    "zai_week_max": 70.0,      # percent of the week for Z.ai; the rest is Hermes's
    "ergo_maand_usd": 20.0,    # dollars per calendar month for Ergo
    "ergo_dag_usd": 2.0,       # dollars per calendar day for Ergo
    "ergo_vijf_uur_usd": 0.35,   # dollars per 5-hour window for Ergo (fixed, indicative)
    "ergo_week_usd": 4.60,       # dollars per calendar week for Ergo (fixed, indicative; not for skipping)
    "ergo_vijf_uur_max": 100.0,  # percent of Ergo's own 5h budget (not a provider limit)
    "max_leeftijd_min": 15.0,  # minutes: older figures count as unknown
    "claude_api_maand_usd": 90.0,  # dollars per credit cycle (from the 30th) for the Claude API reviewer
    "claude_api_dag_usd": 5.0,     # dollars per calendar day for the Claude API reviewer
}

NAMES = {"ergo": "Ergo", "claude_api": "Claude API", "codex": "Codex", "zai": "Z.ai", "claude": "Claude"}


def limits(env: Env) -> dict[str, float]:
    """The thresholds: ``[budget]`` of the poortwachter's config over the defaults."""
    out = dict(DEFAULTS)
    path = env.poortwachter_config
    if path is None:
        return out
    try:
        import tomllib

        with open(path, "rb") as stream:
            section = tomllib.load(stream).get("budget")
    except (OSError, ValueError):
        return out
    if isinstance(section, dict):
        for key in DEFAULTS:
            value = section.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                out[key] = float(value)
    return out


def age_seconds(status: AgentStatus) -> float | None:
    """How old the row's figures are; a live row is fresh."""
    if status.freshness_kind == "live":
        return 0.0
    if status.freshness_kind in ("cache", "activity"):
        return status.source_age
    return None


def week_elapsed_percent(window, now: float) -> float | None:
    """The elapsed share of the weekly window, 0..100; a rolling window
    (no reset instant, a fixed label) counts as fully elapsed."""
    if window.resets_at is None:
        return 100.0 if window.reset_label else None
    minutes = window.nominal_minutes or WEEK_MINUTES
    left = max(0.0, window.resets_at - now)
    return min(100.0, max(0.0, 100.0 * (1 - left / (minutes * 60))))


def _spend_since(env: Env, start: float, now: float) -> float:
    from .adapters import ergo

    return sum(cost for tijd, cost in ergo.read_entries(env) if start <= tijd <= now)


def month_spend(env: Env, now: float) -> float:
    """Ergo's dollars in the calendar month of ``now`` (local time)."""
    t = time.localtime(now)
    return _spend_since(env, time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1)), now)


def day_spend(env: Env, now: float) -> float:
    """Ergo's dollars on the calendar day of ``now`` (local time)."""
    t = time.localtime(now)
    return _spend_since(env, time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)), now)


def check(key: str, status: AgentStatus | None, env: Env, now: float,
          lim: dict[str, float] | None = None) -> tuple[bool, str]:
    """``(within budget, short reason)``; the reason is empty when within."""
    lim = lim or limits(env)
    if key == "claude_api":                    # no row: only its own dollars count
        from . import claude_api

        if claude_api.cycle_spend(env, now) >= lim["claude_api_maand_usd"]:
            return False, "maandbudget op"
        if claude_api.day_spend(env, now) >= lim["claude_api_dag_usd"]:
            return False, "dagbudget op"
        return True, ""
    if status is None:
        return False, "geen cijfers"
    if status.availability == "no-key":
        return False, "geen sleutel"
    if status.availability == "error":
        return False, "cijfers niet leesbaar"
    if key == "ergo":
        five = status.five_hour
        if five is not None and five.used_percent is not None and five.used_percent >= lim["ergo_vijf_uur_max"]:
            return False, "5u-budget op"
        if month_spend(env, now) >= lim["ergo_maand_usd"]:
            return False, "maandbudget op"
        if day_spend(env, now) >= lim["ergo_dag_usd"]:
            return False, "dagbudget op"
        return True, ""
    age = age_seconds(status)
    if age is None:
        return False, "cijfers onbekend"
    if age > lim["max_leeftijd_min"] * 60:
        return False, f"cijfers ouder dan {lim['max_leeftijd_min']:g} min"
    five, week = status.five_hour, status.weekly
    if five is None or five.used_percent is None or week is None or week.used_percent is None:
        return False, "cijfers onbekend"
    if five.used_percent >= lim["vijf_uur_max"]:
        return False, "5u-budget op"
    elapsed = week_elapsed_percent(week, now)
    if elapsed is None:
        return False, "weektempo onbekend"
    if week.used_percent > elapsed + lim["week_marge"]:
        return False, "week boven tempo"
    if key == "zai" and week.used_percent > lim["zai_week_max"]:
        return False, f"week boven {lim['zai_week_max']:g}% (reserve Hermes)"
    return True, ""
