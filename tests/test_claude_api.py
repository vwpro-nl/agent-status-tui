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
from agentstatus.render import render, render_frame, visible_len  # noqa: E402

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

    def test_label_in_whole_dollars(self):
        self.assertEqual(claude_api.label(0.04, 90), "API 0/90")
        self.assertEqual(claude_api.label(4.6, 90), "API 5/90")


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

    def test_second_in_the_order_and_on_the_claude_row(self):
        self.conf.write_text("[claude_api]\naan = true\n")
        self.write({"tijd": ts(2026, 12, 1, 8), "kosten_usd": 4.2})
        rows = [row("codex", "CODEX", 30, 10), row("claude", "CLAUDE", 10, 20)]
        c = reviewers.choice(rows, self.env, NOW)
        self.assertEqual([(x["key"], x["rang"], x["staat"]) for x in c],
                         [("ergo", 1, "skipped"), ("claude_api", 2, "active"), ("codex", 3, "standby"),
                          ("zai", 4, "skipped"), ("claude", 5, "standby")])
        marked = {s.key: s for s in reviewers.annotate(rows, self.env, NOW)}
        self.assertEqual((marked["claude"].side_label, marked["claude"].side_rank, marked["claude"].side_state),
                         ("API 4/90", 2, "active"))
        self.assertIsNone(marked["codex"].side_label)

    def test_off_by_default_no_side_column(self):
        self.write({"tijd": ts(2026, 12, 1, 8), "kosten_usd": 4.2})
        rows = [row("claude", "CLAUDE", 10, 20)]
        self.assertIsNone(reviewers.annotate(rows, self.env, NOW)[0].side_label)
        self.assertEqual(reviewers.choice(rows, self.env, NOW)[1]["reden"], "uit")


class SideColumnRenderTests(unittest.TestCase):
    def rows(self, side=True):
        base = [row("claude", "CLAUDE", 10, 20), row("codex", "CODEX", 30, 40),
                row("ergo", "ERGO", 50, 20), row("zai", "Z.AI", 5, 5)]
        if side:
            base[0] = dataclasses.replace(base[0], reviewer_rank=5, reviewer_state="standby",
                                          side_label="API 0/90", side_rank=2, side_state="active")
        return base

    def test_62x7_pane_keeps_seven_lines_and_shows_the_label(self):
        frame = render_frame(self.rows(), NOW, 60, NOW + 30, 62, 7)
        lines = strip_ansi(frame).splitlines()
        self.assertEqual(len(lines), 7)
        self.assertTrue(all(visible_len(x) == 62 for x in lines))
        claude = next(x for x in lines if "CLAUDE" in x)
        self.assertIn("²API 0/90", claude)
        self.assertNotIn("…", claude)
        codex = next(x for x in lines if "CODEX" in x)
        self.assertEqual(codex.index("LIVE"), claude.index("LIVE"))   # the data column stays in place

    def test_no_side_label_no_extra_column(self):
        plain = strip_ansi(render(self.rows(False), NOW, 60, NOW + 30, 60))
        self.assertNotIn("API", plain)
        self.assertTrue(any(x.rstrip().endswith("LIVE") for x in plain.splitlines()))

    def test_full_width_too(self):
        plain = strip_ansi(render(self.rows(), NOW, 60, NOW + 30, 100))
        self.assertIn("²API 0/90", plain)
        self.assertTrue(all(visible_len(x) <= 100 for x in plain.splitlines()))


if __name__ == "__main__":
    unittest.main()
