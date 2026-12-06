"""The poortwachter's "Claude API" reviewer: credit cycle from the 30th, budget rule, the side column."""

import dataclasses
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _fixtures import make_env, strip_ansi  # noqa: E402

from agentstatus import budget, claude_api, reviewers  # noqa: E402
from agentstatus.model import AgentStatus, Window  # noqa: E402
from agentstatus.render import render_frame  # noqa: E402

NOW = dt.datetime(2026, 12, 4, 12, 0).timestamp()      # local time


def ts(*args):
    return dt.datetime(*args).timestamp()


def row(key, name, five, week):
    return AgentStatus(key=key, display_name=name, five_hour=Window(five, NOW + 3600, 300),
                       weekly=Window(week, NOW + 86400, 10080), freshness_kind="live", source_age=0.0,
                       last_activity=NOW, availability="ok")


class CycleTests(unittest.TestCase):
    def test_cycle_starts_on_the_30th(self):
        self.assertEqual(claude_api.cycle_start(NOW), ts(2026, 11, 30))
        self.assertEqual(claude_api.cycle_start(ts(2026, 11, 30, 0, 0)), ts(2026, 11, 30))
        self.assertEqual(claude_api.cycle_start(ts(2026, 11, 29, 23, 59)), ts(2026, 10, 30))
        self.assertEqual(claude_api.cycle_start(ts(2026, 12, 31, 8)), ts(2026, 12, 30))

    def test_a_month_without_a_30th_uses_its_last_day(self):
        self.assertEqual(claude_api.cycle_start(ts(2027, 3, 5)), ts(2027, 2, 28))
        self.assertEqual(claude_api.cycle_start(ts(2027, 2, 28, 1)), ts(2027, 2, 28))
        self.assertEqual(claude_api.cycle_start(ts(2027, 2, 27)), ts(2027, 1, 30))
        self.assertEqual(claude_api.cycle_start(ts(2027, 1, 10)), ts(2026, 12, 30))


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.log, self.conf = root / "claude-api-gebruik.jsonl", root / "config.toml"
        self.env = dataclasses.replace(make_env(root), claude_api_usage=self.log, poortwachter_config=self.conf)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, *lines):
        self.log.write_text("".join(json.dumps(x) + "\n" for x in lines) + "kapot\n{}\n")

    def test_spend_per_cycle_and_day(self):
        self.write({"tijd": ts(2026, 11, 29, 23), "kosten_usd": 50},     # the previous cycle
                   {"tijd": ts(2026, 11, 30, 9), "kosten_usd": 3.5},
                   {"tijd": ts(2026, 12, 4, 8), "kosten_usd": 1.25},
                   {"tijd": ts(2026, 12, 4, 9), "kosten_usd": "veel"},
                   {"tijd": True, "kosten_usd": 9})
        self.assertAlmostEqual(claude_api.cycle_spend(self.env, NOW), 4.75)
        self.assertAlmostEqual(claude_api.day_spend(self.env, NOW), 1.25)

    def test_within_until_day_or_cycle_budget(self):
        lim = budget.limits(self.env)
        self.assertEqual((lim["claude_api_maand_usd"], lim["claude_api_dag_usd"]), (90.0, 5.0))
        self.assertEqual(budget.check("claude_api", None, self.env, NOW), (True, ""))
        self.write({"tijd": ts(2026, 12, 4, 8), "kosten_usd": 5.0})
        self.assertEqual(budget.check("claude_api", None, self.env, NOW), (False, "dagbudget op"))
        self.write({"tijd": ts(2026, 12, 1, 8), "kosten_usd": 90.0})
        self.assertEqual(budget.check("claude_api", None, self.env, NOW), (False, "maandbudget op"))
        self.conf.write_text("[budget]\nclaude_api_maand_usd = 100\nclaude_api_dag_usd = 1\n")
        self.assertEqual(budget.check("claude_api", None, self.env, NOW), (True, ""))

    def test_second_in_the_order_not_drawn_on_the_claude_row(self):
        self.conf.write_text("[claude_api]\naan = true\n")
        self.write({"tijd": ts(2026, 12, 1, 8), "kosten_usd": 4.2})
        rows = [row("codex", "CODEX", 30, 10), row("claude", "CLAUDE", 10, 20)]
        c = reviewers.choice(rows, self.env, NOW)
        self.assertEqual([(x["key"], x["rang"], x["staat"]) for x in c],
                         [("ergo", 1, "skipped"), ("claude_api", 2, "active"), ("codex", 3, "standby"),
                          ("zai", 4, "skipped"), ("claude", 5, "standby")])
        marked = {s.key: s for s in reviewers.annotate(rows, self.env, NOW)}
        self.assertEqual((marked["claude"].reviewer_rank, marked["claude"].reviewer_state), (5, "standby"))
        plain = strip_ansi(render_frame(list(marked.values()), NOW, 60, NOW + 30, 62, 7))
        self.assertNotIn("API", plain)
        self.assertTrue(any(x.rstrip().endswith("LIVE") for x in plain.splitlines()))

    def test_keuze_gives_its_dollars(self):
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        from agentstatus import cli

        self.conf.write_text("[claude_api]\naan = true\n")
        self.write({"tijd": ts(2026, 12, 1, 8), "kosten_usd": 4.2}, {"tijd": ts(2026, 12, 4, 8), "kosten_usd": 0.083216})
        out = io.StringIO()
        with mock.patch.object(cli, "collect", return_value=[row("claude", "CLAUDE", 10, 20)]), \
                mock.patch.object(cli.time, "time", return_value=NOW), redirect_stdout(out):
            self.assertEqual(cli._keuze(self.env), 0)
        api = json.loads(out.getvalue())["reviewers"][1]
        self.assertEqual((api["key"], api["staat"], api["cyclus_usd"], api["dag_usd"]),
                         ("claude_api", "active", 4.2832, 0.0832))

    def test_off_by_default(self):
        self.assertEqual(reviewers.choice([row("claude", "CLAUDE", 10, 20)], self.env, NOW)[1]["reden"], "uit")


if __name__ == "__main__":
    unittest.main()


class HeaderTests(unittest.TestCase):
    """The pane's title line: ``API $<spent>/<budget>`` right-aligned, coloured by the budgets."""

    REVIEW = "23:26 Codex – Ergo 5u-budget op, Claude API dagbudget op, langere uitleg"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.log, self.conf = root / "claude-api-gebruik.jsonl", root / "config.toml"
        self.env = dataclasses.replace(make_env(root), claude_api_usage=self.log, poortwachter_config=self.conf)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, *lines):
        self.log.write_text("".join(json.dumps(x) + "\n" for x in lines))

    def test_whole_dollars_and_levels(self):
        self.write({"tijd": ts(2026, 12, 1, 8), "kosten_usd": 11.5})
        self.assertEqual(claude_api.header(self.env, NOW), ("API $12/90", "ok"))
        self.write({"tijd": ts(2026, 12, 1, 8), "kosten_usd": 72.0})          # 80 % of 90
        self.assertEqual(claude_api.header(self.env, NOW), ("API $72/90", "warn"))
        self.write({"tijd": ts(2026, 12, 1, 8), "kosten_usd": 90.2})
        self.assertEqual(claude_api.header(self.env, NOW), ("API $90/90", "op"))
        self.write({"tijd": ts(2026, 12, 1, 8), "kosten_usd": 3}, {"tijd": ts(2026, 12, 4, 7), "kosten_usd": 5.0})
        self.assertEqual(claude_api.header(self.env, NOW), ("API $8/90", "op"))   # day budget spent today
        self.write({"tijd": ts(2026, 12, 3, 7), "kosten_usd": 5.0})               # yesterday's day: no matter
        self.assertEqual(claude_api.header(self.env, NOW), ("API $5/90", "ok"))
        self.write({"tijd": ts(2026, 11, 29, 7), "kosten_usd": 80.0})             # the previous cycle
        self.assertEqual(claude_api.header(self.env, NOW), ("API $0/90", "ok"))

    def test_budget_from_the_poortwachter_config(self):
        self.conf.write_text("[budget]\nclaude_api_maand_usd = 120\nclaude_api_dag_usd = 2\n")
        self.write({"tijd": ts(2026, 12, 4, 8), "kosten_usd": 1.0})
        self.assertEqual(claude_api.header(self.env, NOW), ("API $1/120", "ok"))
        self.write({"tijd": ts(2026, 12, 4, 8), "kosten_usd": 2.0})
        self.assertEqual(claude_api.header(self.env, NOW), ("API $2/120", "op"))

    def test_missing_or_unreadable_log_is_unknown(self):
        self.assertEqual(claude_api.header(self.env, NOW), ("API ?", "unknown"))
        self.log.write_text("kapot\nook kapot\n")
        self.assertEqual(claude_api.header(self.env, NOW), ("API ?", "unknown"))
        self.log.write_text("")
        self.assertEqual(claude_api.header(self.env, NOW), ("API $0/90", "ok"))   # empty: nothing spent yet
        self.log.unlink(); self.log.mkdir()
        self.assertEqual(claude_api.header(self.env, NOW), ("API ?", "unknown"))
        env = dataclasses.replace(self.env, claude_api_usage=None)
        self.assertEqual(claude_api.header(env, NOW), ("API ?", "unknown"))

    def frame(self, width, review, api):
        rows = [row("codex", "CODEX", 30, 10), row("claude", "CLAUDE", 10, 20)]
        return render_frame(rows, NOW, 60, NOW + 30, width, 7, review, api)

    def test_title_line_at_the_pane_width_and_ten_narrower(self):
        from agentstatus.model import GREEN, MUTED, ORANGE, RED
        for width in (62, 52):
            for review in (None, "23:26 Codex", self.REVIEW):
                with self.subTest(width=width, review=review):
                    out = self.frame(width, review, ("API $12/90", "ok"))
                    first = strip_ansi(out.splitlines()[0])
                    inner = first[1:-1]                       # one-cell side margins
                    self.assertEqual(len(first), width)
                    self.assertTrue(inner.endswith("API $12/90"), inner)
                    left = inner[: -len("API $12/90")]
                    self.assertTrue(left.endswith("  "), repr(left))   # at least 2 free columns
                    self.assertIn("AGENT", left)
                    if review == self.REVIEW:
                        self.assertIn("…", left)
                    self.assertEqual(len(out.splitlines()), len(self.frame(width, review, None).splitlines()))   # no extra line
        for level, colour in (("ok", GREEN), ("warn", ORANGE), ("op", RED), ("unknown", MUTED)):
            text = "API ?" if level == "unknown" else "API $1/90"
            self.assertIn(colour + text, self.frame(62, "23:26 Codex", (text, level)).splitlines()[0])

    def test_api_part_is_never_cut(self):
        for width in (24, 16, 13):
            first = strip_ansi(self.frame(width, self.REVIEW, ("API $100/100", "op")).splitlines()[0])
            self.assertTrue(first.rstrip().endswith("API $100/100") or width - 2 < len("API $100/100"), (width, first))
        first = strip_ansi(self.frame(14, None, ("API $100/100", "op")).splitlines()[0])
        self.assertIn("API $100/100", first)

    def test_cli_frame_passes_it_through(self):
        from unittest import mock

        from agentstatus import cli
        with mock.patch.object(cli.shutil, "get_terminal_size", return_value=os.terminal_size((62, 7))):
            out = cli._build_frame([row("codex", "CODEX", 30, 10)], NOW, 60, NOW + 30, "23:26 Codex",
                                   ("API $3/90", "ok"))
        self.assertTrue(strip_ansi(out.splitlines()[0]).rstrip().endswith("API $3/90"))

