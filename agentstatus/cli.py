"""CLI entry point and the display loop.

Two clocks, exactly as in the sibling tools:

* a ~1 second display heartbeat that only re-renders (the footer countdown and
  each window's reset countdown tick against the live clock);
* a ~60 second real data refresh that re-polls every provider.

A heartbeat redraw never calls :func:`collect`.

An interactive frame never scrolls the pane, even when it fills the last row:
autowrap is off and the cursor hidden while the dashboard runs, every line is
written at its own row from 1,1 (overwriting, then erased to the end of the
line), nothing follows the last line (no line feed), the rest of the screen is
erased below it, and the frame is cut to the pane's height beforehand.
"""

from __future__ import annotations

import argparse
import json
import shutil
import signal
import sys
import time
from typing import Any

from .env import Env
from .model import CSI, RESET
from .poll import collect
from .render import render_frame
from . import claude_api
from .budget import age_seconds, limits
from . import reviewers
from .reviewers import choice, last_review


AUTOWRAP_OFF = CSI + "?7l"
AUTOWRAP_ON = CSI + "?7h"
CURSOR_HIDE = CSI + "?25l"
CURSOR_SHOW = CSI + "?25h"


def paint(frame: str) -> str:
    """The escape sequence that draws ``frame`` in place, without a line feed:
    each line at its own row from column 1, erased to the end of the line,
    then everything below the last line erased."""
    lines = frame.split("\n") if frame else []
    out = [CSI + "H"]
    for row, line in enumerate(lines, start=1):
        out.append(f"{CSI}{row};1H{line}{RESET}{CSI}K")
    out.append(CSI + "J" if lines else CSI + "2J")
    return "".join(out)


def _build_frame(agents, now, interval, next_refresh_at, review=None, api=None) -> str:
    size = shutil.get_terminal_size((80, 24))
    return render_frame(
        agents, now, interval, next_refresh_at,
        max(1, size.columns), max(1, size.lines), review, api,
    )


def _keuze(env: Env) -> int:
    """``--keuze``: the poortwachter's reviewer choice as one JSON object on
    stdout, from the same rows as the dashboard: per reviewer in the order
    whether it is on, within budget, why not, and the figures behind it;
    plus the order mode in force (``modus``: vast or rotatie, ``rotatie_tot``),
    the order (``volgorde``), who would review now (``volgende``) and each
    reviewer's last review (``laatste_review``)."""
    now = time.time()
    statuses = collect(env, now, None)
    by_key = {s.key: s for s in statuses}

    def window(w):
        if w is None:
            return None
        return {"procent": w.used_percent, "reset": w.resets_at, "minuten": w.nominal_minutes}

    out = []
    chosen = choice(statuses, env, now)
    for c in chosen:
        s = by_key.get(c["key"])
        c["vijf_uur"] = window(s.five_hour) if s else None
        c["week"] = window(s.weekly) if s else None
        c["leeftijd_s"] = age_seconds(s) if s else None
        if c["key"] == "claude_api":           # no row: its own dollars, of the credit cycle and the day
            c["cyclus_usd"] = round(claude_api.cycle_spend(env, now), 4)
            c["dag_usd"] = round(claude_api.day_spend(env, now), 4)
        out.append(c)
    m = reviewers.mode(env, now)
    last = reviewers.last_reviews(env)
    nxt = next((c["key"] for c in chosen if c["staat"] == "active"), None)
    sys.stdout.write(json.dumps({
        "tijd": now, "limieten": limits(env),
        "modus": m["modus"], "modus_ingesteld": m["ingesteld"], "rotatie_tot": m["tot"],
        "volgorde": [c["key"] for c in chosen], "volgende": nxt,
        "laatste_review": {k: last.get(k) for k in reviewers.ORDER},
        "reviewers": out}) + "\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    effective_argv = list(sys.argv[1:] if argv is None else argv)
    if effective_argv and effective_argv[0] == "keepalive":
        # Likewise: imported only through this explicit route.
        from .keepalive.cli import main as keepalive_main
        return keepalive_main(effective_argv[1:])
    if effective_argv and effective_argv[0] == "doctor":
        # Likewise: imported only through this explicit route.
        from .doctor import main as doctor_main
        return doctor_main(effective_argv[1:])

    parser = argparse.ArgumentParser(
        prog="agent-status-tui",
        description="Compact one-table status for the local Codex / Claude / Z.ai agents.",
    )
    parser.add_argument("--once", action="store_true", help="render once and exit")
    parser.add_argument(
        "--keuze", action="store_true",
        help="print the poortwachter's reviewer choice (budget per reviewer) as JSON and exit",
    )
    parser.add_argument(
        "--interval", type=float, default=60, help="data refresh interval in seconds"
    )
    args = parser.parse_args(effective_argv)

    env = Env.resolve()
    if args.keuze:
        return _keuze(env)
    interactive = sys.stdout.isatty() and not args.once
    interval = max(1.0, args.interval)

    running = True

    def stop(_signum: int, _frame: Any) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    if interactive:
        sys.stdout.write(CURSOR_HIDE + AUTOWRAP_OFF + CSI + "2J")
    try:
        now = time.time()
        agents = collect(env, now, None)
        review = last_review(env)
        api = claude_api.header(env, now)
        previous = {s.key: s for s in agents}
        next_refresh_at = now + interval

        while running:
            now = time.time()
            frame = _build_frame(agents, now, args.interval, next_refresh_at, review, api)
            if interactive:
                sys.stdout.write(paint(frame))
            else:
                sys.stdout.write(frame + "\n")
            sys.stdout.flush()

            if args.once or not interactive:
                break

            tick_deadline = time.monotonic() + 1.0
            while running and time.monotonic() < tick_deadline:
                time.sleep(min(0.2, max(0.0, tick_deadline - time.monotonic())))

            if running and time.time() >= next_refresh_at:
                now = time.time()
                agents = collect(env, now, previous)
                review = last_review(env)
                api = claude_api.header(env, now)
                previous = {s.key: s for s in agents} or previous
                next_refresh_at = now + interval
    finally:
        if interactive:
            sys.stdout.write(RESET + AUTOWRAP_ON + CURSOR_SHOW)
            sys.stdout.flush()
    return 0
