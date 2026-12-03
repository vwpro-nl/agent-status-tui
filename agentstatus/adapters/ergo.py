"""Ergo (Amazon Ergo on Bedrock) adapter.

Ergo has no quota or rate-limit surface of its own; it is pay per token. Its
row is a spending meter built from one local file,
``~/.local/state/ergo-gebruik.jsonl``: one JSON line per use, appended by the
poortwachter (one line per Ergo review) and by ``opencode-ergo`` (one line per
call), with the fields ``invoer`` (input tokens, cached ones included),
``cache`` (cached input tokens), ``uitvoer`` (output tokens, reasoning
included) and ``tijd`` (epoch seconds). Nothing is fetched over the network.

Cost per line, in dollars per million tokens: uncached input 1, cached input
0.03, output 3. The budget is $20 per month; the two windows are rolling
shares of it:

* 5h: the spend of the last 5 hours against 20 x 5 / 730 (a month of 730 h);
* week: the spend of the last 7 days against 20 x 7 / 30.4.

A rolling window has no reset instant, so the reset column shows the money
instead, in whole cents: spent/budget (``16/14`` for 5h, ``61/461`` for the
week); a text wider than the column is cut, the column never widens. The
meter has no elapsed marker. A share
above 100% is shown as it is (the meter is full). The data column is LIVE:
the file is read on every refresh.
"""

from __future__ import annotations

import json

from ..env import Env
from ..model import AgentStatus, Detection, Window

KEY = "ergo"
DISPLAY_NAME = "ERGO"

PRICE_INPUT = 1.00          # $ per million uncached input tokens
PRICE_CACHE = 0.03          # $ per million cached input tokens
PRICE_OUTPUT = 3.00         # $ per million output tokens
MONTH_BUDGET = 20.0         # $ per month = 100%
FIVE_HOUR_BUDGET = MONTH_BUDGET * 5 / 730
WEEK_BUDGET = MONTH_BUDGET * 7 / 30.4
FIVE_HOUR_SECONDS = 5 * 3600
WEEK_SECONDS = 7 * 86400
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
    """``spent/budget`` in whole cents, e.g. ``16/14``."""
    return f"{round(spend * 100)}/{round(budget * 100)}"


def detect(env: Env) -> Detection:
    entries = read_entries(env)
    last = max((t for t, _ in entries), default=None)
    present = env.ergo_usage is not None and env.ergo_usage.exists()
    return Detection(installed=present, ever_used=bool(entries), last_activity=last)


def poll(env: Env, now: float) -> AgentStatus:
    entries = read_entries(env)
    spend_5h = sum(c for t, c in entries if now - FIVE_HOUR_SECONDS < t <= now)
    spend_week = sum(c for t, c in entries if now - WEEK_SECONDS < t <= now)
    last = max((t for t, _ in entries), default=None)
    return AgentStatus(
        key=KEY,
        display_name=DISPLAY_NAME,
        five_hour=Window(spend_5h / FIVE_HOUR_BUDGET * 100, None, None, reset_label=cents_label(spend_5h, FIVE_HOUR_BUDGET)),
        weekly=Window(spend_week / WEEK_BUDGET * 100, None, None, reset_label=cents_label(spend_week, WEEK_BUDGET)),
        freshness_kind="live",
        source_age=0.0,
        last_activity=last,
        availability="ok",
        detail=f"${spend_week:.2f} in 7 days",
    )
