"""Ergo (Amazon Ergo on Bedrock) adapter.

Ergo has no quota or rate-limit surface of its own; it is pay per token. Its
row is a spending meter built from one local file,
``~/.local/state/ergo-gebruik.jsonl``: one JSON line per use, appended by the
poortwachter (one line per Ergo review) and by ``opencode-ergo`` (one line per
call), with the fields ``invoer`` (input tokens, cached ones included),
``cache`` (cached input tokens), ``uitvoer`` (output tokens, reasoning
included) and ``tijd`` (epoch seconds). Nothing is fetched over the network.

Cost per line, in dollars per million tokens: uncached input 1, cached input
0.03, output 3. The budgets follow the calendar month, from ``[budget]`` of
the poortwachter's ``config.toml`` (see ``budget.py``): 5h = month
(``ergo_maand_usd``, $20) / days in the month / ``ergo_werkuren`` (12) x 5,
week = month / days in the month x 7 (December: $0.269 and $4.52). The
windows work like the other agents':

* 5h: starts at the first use after the previous window ended and lasts
  5 hours (a session window); without a window running the meter is 0%;
* week: the calendar week, from Monday 00:00 local time.

So the white elapsed marker shows the elapsed share of each window. The reset
column shows the money instead of the countdown: 5h in whole cents
spent/budget (``4/27``), the week in cents too (``33/452``) or, when that does
not fit the column, in dollars with one decimal (``0,3/4,5``). Nothing is cut:
the renderer widens the reset column for a label that still does not fit. A
share above 100% is shown as it is (the meter is full). The data column is
LIVE: the file is read on every refresh.
"""

from __future__ import annotations

import calendar
import json
import time

from ..env import Env
from ..model import AgentStatus, Detection, Window

KEY = "ergo"
DISPLAY_NAME = "ERGO"

PRICE_INPUT = 1.00          # $ per million uncached input tokens
PRICE_CACHE = 0.03          # $ per million cached input tokens
PRICE_OUTPUT = 3.00         # $ per million output tokens
FIVE_HOUR_SECONDS = 5 * 3600
MAX_BYTES = 4_000_000       # read at most the last 4 MB of the log


def _count(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def line_cost(entry: dict) -> float:
    """Dollars of one usage line; malformed fields count as 0."""
    invoer = _count(entry.get("invoer"))
    cache = _count(entry.get("cache"))
    uitvoer = _count(entry.get("uitvoer"))
    uncached = max(0, invoer - cache)
    return (uncached * PRICE_INPUT + cache * PRICE_CACHE + uitvoer * PRICE_OUTPUT) / 1_000_000


def read_entries(env: Env) -> list[tuple[float, float]]:
    """``[(tijd, cost), …]`` from the usage log; unreadable lines are skipped."""
    path = env.ergo_usage
    if path is None:
        return []
    try:
        with open(path, "rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - MAX_BYTES))
            data = stream.read()
    except OSError:
        return []
    if size > MAX_BYTES:
        data = data.split(b"\n", 1)[-1]        # drop the partial first line
    entries = []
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
        entries.append((float(tijd), line_cost(entry)))
    return entries


def cents_label(spend: float, budget: float) -> str:
    """``spent/budget`` in whole cents, e.g. ``4/27``."""
    return f"{round(spend * 100)}/{round(budget * 100)}"


def dollars_label(spend: float, budget: float) -> str:
    """``spent/budget`` in dollars with one decimal and a decimal comma, e.g. ``0,3/4,5``."""
    return f"{spend:.1f}/{budget:.1f}".replace(".", ",")


def detect(env: Env) -> Detection:
    entries = read_entries(env)
    last = max((t for t, _ in entries), default=None)
    present = env.ergo_usage is not None and env.ergo_usage.exists()
    return Detection(installed=present, ever_used=bool(entries), last_activity=last)


def five_hour_window(times: list[float], now: float) -> float | None:
    """Start of the 5-hour window running at ``now``, or ``None``: a window
    starts at the first use after the previous one ended."""
    start = None
    for t in sorted(t for t in times if t <= now):
        if start is None or t >= start + FIVE_HOUR_SECONDS:
            start = t
    if start is None or now >= start + FIVE_HOUR_SECONDS:
        return None
    return start


def week_start(now: float) -> float:
    """Monday 00:00 local time of the calendar week of ``now``."""
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday - t.tm_wday, 0, 0, 0, 0, 0, -1))


def budgets(env: Env, now: float) -> tuple[float, float]:
    """``(5h, week)`` budgets in dollars for the calendar month of ``now``:
    month / days / working hours x 5 and month / days x 7."""
    from ..budget import DEFAULTS, limits

    lim = limits(env)
    t = time.localtime(now)
    days = calendar.monthrange(t.tm_year, t.tm_mon)[1]
    hours = lim["ergo_werkuren"] if lim["ergo_werkuren"] > 0 else DEFAULTS["ergo_werkuren"]
    per_day = lim["ergo_maand_usd"] / days
    return per_day / hours * 5, per_day * 7


def _share(spend: float, budget: float) -> float:
    return spend / budget * 100 if budget > 0 else (0.0 if spend == 0 else 100.0)


def poll(env: Env, now: float) -> AgentStatus:
    entries = read_entries(env)
    five_budget, week_budget = budgets(env, now)
    start = five_hour_window([t for t, _ in entries], now)
    if start is None:
        spend_5h, five_reset = 0.0, None
    else:
        spend_5h = sum(c for t, c in entries if start <= t <= now)
        five_reset = start + FIVE_HOUR_SECONDS
    monday = week_start(now)
    next_monday = week_start(monday + 8 * 86400)
    spend_week = sum(c for t, c in entries if monday <= t <= now)
    last = max((t for t, _ in entries), default=None)
    return AgentStatus(
        key=KEY,
        display_name=DISPLAY_NAME,
        five_hour=Window(_share(spend_5h, five_budget), five_reset, 300 if five_reset else None,
                         reset_label=cents_label(spend_5h, five_budget)),
        weekly=Window(_share(spend_week, week_budget), next_monday, round((next_monday - monday) / 60),
                      reset_label=cents_label(spend_week, week_budget),
                      reset_label_alt=dollars_label(spend_week, week_budget)),
        freshness_kind="live",
        source_age=0.0,
        last_activity=last,
        availability="ok",
        detail=f"${spend_week:.2f} this week",
    )
