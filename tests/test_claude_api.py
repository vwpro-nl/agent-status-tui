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
