"""The poortwachter's "Claude API" reviewer: its spend, for the budget rule and the Claude row.

The Max plan gives a monthly API credit on the Console organization (it lapses
on the 30th of every month, nothing carries over). The poortwachter spends it
on reviews through the Messages API and appends one JSON line per review to
``~/.local/state/claude-api-gebruik.jsonl``: ``invoer`` (uncached input
tokens), ``cache`` (read from the cache), ``cache_schrijf`` (written to it),
``uitvoer`` (output), ``kosten_usd`` (what the review cost, computed by the
poortwachter at the model's prices) and ``tijd`` (epoch seconds). Nothing is
fetched over the network.

The reviewer has no row of its own; its spend (``cyclus_usd``, ``dag_usd``) is
in ``agent-status-tui --keuze``, and :func:`header` gives the pane's title line
its right-aligned ``API $<spent>/<budget>``. The cycle
starts on the 30th at 00:00 local time (in a month without a 30th: its last
day).
"""

from __future__ import annotations

import calendar
import json
import time

from .env import Env

MAX_BYTES = 4_000_000       # read at most the last 4 MB of the log
CYCLE_DAY = 30


def _cost(value) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return 0.0


def read_entries(env: Env) -> list[tuple[float, float]]:
    """``[(tijd, kosten_usd), …]``; unreadable lines are skipped."""
    return _load(env) or []


def _load(env: Env) -> list[tuple[float, float]] | None:
    """The entries, or None when the log is missing, cannot be read, or has
    content of which no line is a usable entry."""
    path = env.claude_api_usage
    if path is None:
        return None
    try:
        with open(path, "rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - MAX_BYTES))
            data = stream.read()
    except OSError:
        return None
    if size > MAX_BYTES:
        data = data.split(b"\n", 1)[-1]        # drop the partial first line
    out = []
    for raw in data.splitlines():
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        tijd = entry.get("tijd")
        if not isinstance(tijd, (int, float)) or isinstance(tijd, bool):
            continue
        out.append((float(tijd), _cost(entry.get("kosten_usd"))))
    if not out and data.strip():
        return None
    return out


def _anchor(year: int, month: int) -> float:
    day = min(CYCLE_DAY, calendar.monthrange(year, month)[1])
    return time.mktime((year, month, day, 0, 0, 0, 0, 0, -1))


def cycle_start(now: float) -> float:
    """Start of the credit cycle running at ``now``: the latest 30th (or last
    day of a shorter month) at 00:00 local time, not after ``now``."""
    t = time.localtime(now)
    here = _anchor(t.tm_year, t.tm_mon)
    if now >= here:
        return here
    year, month = (t.tm_year - 1, 12) if t.tm_mon == 1 else (t.tm_year, t.tm_mon - 1)
    return _anchor(year, month)


def day_start(now: float) -> float:
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def spend_since(env: Env, start: float, now: float) -> float:
    return sum(c for t, c in read_entries(env) if start <= t <= now)


def cycle_spend(env: Env, now: float) -> float:
    return spend_since(env, cycle_start(now), now)


def day_spend(env: Env, now: float) -> float:
    return spend_since(env, day_start(now), now)


def _dollars(value: float) -> int:
    """Whole dollars, rounded half up (12.5 -> 13)."""
    return int(value + 0.5)


def header(env: Env, now: float) -> tuple[str, str]:
    """``(text, level)`` for the pane's title line: ``API $12/90`` with level
    ``ok``, ``warn`` (from 80 % of the cycle budget) or ``op`` (the day budget
    spent today, or the cycle budget spent); ``API ?`` with level ``unknown``
    when the log is missing or unreadable. The budgets are the poortwachter's
    (``claude_api_maand_usd``, ``claude_api_dag_usd``)."""
    from .budget import limits

    entries = _load(env)
    if entries is None:
        return "API ?", "unknown"
    lim = limits(env)
    cycle_budget, day_budget = lim["claude_api_maand_usd"], lim["claude_api_dag_usd"]
    start, today = cycle_start(now), day_start(now)
    cycle = sum(c for t, c in entries if start <= t <= now)
    day = sum(c for t, c in entries if today <= t <= now)
    if cycle >= cycle_budget or day >= day_budget:
        level = "op"
    elif cycle >= 0.8 * cycle_budget:
        level = "warn"
    else:
        level = "ok"
    return f"API ${_dollars(cycle)}/{_dollars(cycle_budget)}", level
