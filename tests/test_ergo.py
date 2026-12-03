import dataclasses
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _fixtures import make_env, strip_ansi  # noqa: E402

from agentstatus import budget, reviewers  # noqa: E402
from agentstatus.adapters import ergo  # noqa: E402
from agentstatus.model import AgentStatus, Window, time_budget  # noqa: E402
from agentstatus.render import render, render_frame  # noqa: E402

NOW = 1_800_000_000.0


def row(key, name, five=None, week=None, availability="ok", last=NOW):
    return AgentStatus(
        key=key, display_name=name,
        five_hour=None if five is None else Window(five, NOW + 3600, 300),
        weekly=None if week is None else Window(week, NOW + 86400, 10080),
        freshness_kind="live", source_age=0.0, last_activity=last,
        availability=availability,
    )


class ErgoAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.log = root / "ergo-gebruik.jsonl"
        self.env = dataclasses.replace(make_env(root), ergo_usage=self.log)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, *entries, extra=""):
        self.log.write_text("".join(json.dumps(e) + "\n" for e in entries) + extra)

    def test_prices_per_million_tokens(self):
        # 1M input of which 400k cached, 100k output: 0.6 x $1 + 0.4 x $0.03 + 0.1 x $3
        cost = ergo.line_cost({"invoer": 1_000_000, "cache": 400_000, "uitvoer": 100_000})
        self.assertAlmostEqual(cost, 0.6 + 0.012 + 0.3)

    def test_budgets(self):
        self.assertAlmostEqual(ergo.FIVE_HOUR_BUDGET, 20 * 5 / 730)
        self.assertAlmostEqual(ergo.WEEK_BUDGET, 20 * 7 / 30.4)

    def test_rolling_windows_as_budget_share(self):
        self.write(
            {"invoer": 100_000, "cache": 0, "uitvoer": 0, "tijd": NOW - 60},          # $0.10, both
            {"invoer": 0, "cache": 0, "uitvoer": 100_000, "tijd": NOW - 6 * 3600},    # $0.30, week only
            {"invoer": 9_000_000, "cache": 0, "uitvoer": 0, "tijd": NOW - 8 * 86400},  # too old
        )
        status = ergo.poll(self.env, NOW)
        self.assertAlmostEqual(status.five_hour.used_percent, 0.10 / ergo.FIVE_HOUR_BUDGET * 100)
        self.assertAlmostEqual(status.weekly.used_percent, 0.40 / ergo.WEEK_BUDGET * 100)
        self.assertEqual(status.five_hour.reset_label, "10/14")     # cents spent/budget
        self.assertEqual(status.weekly.reset_label, "40/461")
        self.assertEqual(status.freshness_kind, "live")
        self.assertEqual(status.last_activity, NOW - 60)

    def test_rolling_reset_label_has_no_marker(self):
        self.assertEqual(time_budget(Window(40.0, None, None, reset_label="16/14"), NOW),
                         ("16/14", time_budget(None, NOW)[1], None))

    def test_bad_lines_are_skipped(self):
        self.write({"invoer": 1000, "cache": 0, "uitvoer": 0, "tijd": NOW - 1},
                   {"invoer": "veel", "cache": -5, "uitvoer": True, "tijd": NOW - 1},
                   ["geen", "object"], extra="{kapot\n")
        entries = ergo.read_entries(self.env)
        self.assertEqual(len(entries), 2)
        self.assertAlmostEqual(entries[0][1], 0.001)
        self.assertEqual(entries[1][1], 0.0)

    def test_detect(self):
        self.assertFalse(ergo.detect(self.env).ever_used)            # no file
        self.write({"invoer": 1, "cache": 0, "uitvoer": 1, "tijd": NOW - 5})
        detection = ergo.detect(self.env)
        self.assertTrue(detection.ever_used)
        self.assertEqual(detection.last_activity, NOW - 5)
        self.assertFalse(ergo.detect(make_env(Path(self.tmp.name))).ever_used)   # path None


class ReviewerOrderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conf = Path(self.tmp.name) / "config.toml"
        self.env = dataclasses.replace(make_env(Path(self.tmp.name)), poortwachter_config=self.conf)
        self.rows = [row("codex", "CODEX", 30, 40), row("claude", "CLAUDE", 10, 20),
                     row("zai", "Z.AI", 5, 5), row("ergo", "ERGO", 50, 20)]

    def tearDown(self):
        self.tmp.cleanup()

    def states(self, rows=None):
        return {s.key: (s.reviewer_rank, s.reviewer_state)
                for s in reviewers.annotate(rows or self.rows, self.env, NOW)}

    def test_ergo_on_is_first_and_active(self):
        self.conf.write_text("[ergo]\naan = true\n[claude]\nreserve = true\n")
        self.assertEqual(self.states(), {"ergo": (1, "active"), "codex": (2, "standby"),
                                         "claude": (3, "standby"), "zai": (None, None)})

    def test_ergo_off_by_default_then_codex(self):
        self.conf.write_text("[codex]\nmodel = \"x\"\n")
        self.assertEqual(self.states()["ergo"], (1, "skipped"))
        self.assertEqual(self.states()["codex"], (2, "active"))

    def test_zai_gets_4_once_on_and_comes_before_claude(self):
        self.conf.write_text("[zai]\naan = true\n")
        rows = [row("codex", "CODEX", 90, 40), row("claude", "CLAUDE", 10, 20), row("zai", "Z.AI", 5, 5)]
        self.assertEqual(self.states(rows), {"codex": (2, "skipped"), "zai": (4, "active"), "claude": (3, "standby")})

    def test_out_of_budget_and_error_are_skipped(self):
        self.conf.write_text("[ergo]\naan = true\n")
        rows = [row("ergo", "ERGO", 120, 20), row("codex", "CODEX", 30, 40),
                row("claude", "CLAUDE", availability="error")]
        self.assertEqual(self.states(rows), {"ergo": (1, "skipped"), "codex": (2, "active"),
                                             "claude": (3, "skipped")})
        marked = {s.key: s.reviewer_reason for s in reviewers.annotate(rows, self.env, NOW)}
        self.assertEqual(marked["ergo"], "5u-budget op")
        self.assertIsNone(marked["codex"])

    def test_reserve_off_and_missing_row(self):
        self.conf.write_text("[ergo]\naan = true\n[claude]\nreserve = false\n")
        rows = [row("claude", "CLAUDE", 1, 1), row("codex", "CODEX", 10, 1)]
        self.assertEqual(self.states(rows), {"codex": (2, "active"), "claude": (3, "skipped")})

    def test_choice_names_every_reviewer_in_order_with_its_reason(self):
        self.conf.write_text("[ergo]\naan = true\n")
        c = reviewers.choice([row("codex", "CODEX", 90, 40)], self.env, NOW)
        self.assertEqual([(x["key"], x["staat"], x["reden"]) for x in c],
                         [("ergo", "skipped", "geen cijfers"), ("codex", "skipped", "5u-budget op"),
                          ("zai", "skipped", "uit"), ("claude", "skipped", "geen cijfers")])

    def test_broken_or_missing_config_means_defaults(self):
        self.conf.write_text("[ergo\naan = tru")
        self.assertEqual(reviewers.switches(self.env), reviewers.DEFAULT_SWITCHES)
        self.conf.unlink()
        self.assertEqual(reviewers.switches(self.env), reviewers.DEFAULT_SWITCHES)

    def test_last_review_from_the_verdicts(self):
        log = Path(self.tmp.name) / "uitslagen.jsonl"
        env = dataclasses.replace(self.env, poortwachter_verdicts=log)
        self.assertIsNone(reviewers.last_review(env))
        log.write_text(json.dumps({"tijd": NOW - 60, "beoordeeld_door": "Codex", "uitslag": "GEEN BLOCKER"}) + "\n"
                       + json.dumps({"tijd": NOW, "keuze_tekst": "Codex – Ergo 5u-budget op\x1b[31m\u2028",
                                     "uitslag": "OPMERKING"}, ensure_ascii=False) + "\nkapot\n")
        text = reviewers.last_review(env)
        self.assertTrue(text.endswith(" Codex – Ergo 5u-budget op[31m"), text)
        self.assertNotIn("\x1b", text)


def wrow(key, five, week, week_left_h=84.0, kind="live", age=0.0, availability="ok"):
    """A row with a weekly window that resets in ``week_left_h`` hours (84 h: half the week elapsed)."""
    return AgentStatus(
        key=key, display_name=key.upper(),
        five_hour=None if five is None else Window(five, NOW + 3600, 300),
        weekly=None if week is None else Window(week, NOW + week_left_h * 3600, 10080),
        freshness_kind=kind, source_age=age, last_activity=NOW, availability=availability)


class BudgetRuleTests(unittest.TestCase):
    """The rule with simulated figures: 5h < 85%, week <= elapsed + 10, Z.ai week <= 70, Ergo month < $20,
    figures known and at most 15 minutes old."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.conf = root / "config.toml"
        self.log = root / "ergo-gebruik.jsonl"
        self.env = dataclasses.replace(make_env(root), poortwachter_config=self.conf, ergo_usage=self.log)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, key, status):
        return budget.check(key, status, self.env, NOW)

    def test_five_hour_below_85(self):
        self.assertEqual(self.check("codex", wrow("codex", 84.9, 10)), (True, ""))
        self.assertEqual(self.check("codex", wrow("codex", 85, 10)), (False, "5u-budget op"))

    def test_week_pace_elapsed_plus_10(self):
        # half the week elapsed: up to 60% is within
        self.assertEqual(self.check("claude", wrow("claude", 1, 60)), (True, ""))
        self.assertEqual(self.check("claude", wrow("claude", 1, 60.5)), (False, "week boven tempo"))
        # the week just started (3% elapsed), 17% used: above the pace
        self.assertEqual(self.check("codex", wrow("codex", 11, 17, week_left_h=162.4)), (False, "week boven tempo"))

    def test_zai_keeps_30_percent_for_hermes(self):
        late = dict(week_left_h=10.0)     # 94% elapsed: the pace allows 100+
        self.assertEqual(self.check("zai", wrow("zai", 1, 70, **late)), (True, ""))
        self.assertEqual(self.check("zai", wrow("zai", 1, 71, **late)), (False, "week boven 70% (reserve Hermes)"))
        self.assertEqual(self.check("claude", wrow("claude", 1, 71, **late)), (True, ""))

    def test_unknown_or_old_figures_are_out(self):
        self.assertEqual(self.check("codex", None), (False, "geen cijfers"))
        self.assertEqual(self.check("codex", wrow("codex", 1, 1, availability="error")), (False, "cijfers niet leesbaar"))
        self.assertEqual(self.check("codex", wrow("codex", None, 1)), (False, "cijfers onbekend"))
        self.assertEqual(self.check("claude", wrow("claude", 1, 1, kind="cache", age=14 * 60)), (True, ""))
        self.assertEqual(self.check("claude", wrow("claude", 1, 1, kind="cache", age=16 * 60)),
                         (False, "cijfers ouder dan 15 min"))
        self.assertEqual(self.check("claude", wrow("claude", 1, 1, kind="none", age=None)), (False, "cijfers onbekend"))

    def test_ergo_rolling_windows_and_month(self):
        rolling = lambda five, week: AgentStatus(
            key="ergo", display_name="ERGO", five_hour=Window(five, None, None, reset_label="1/14"),
            weekly=Window(week, None, None, reset_label="1/461"), freshness_kind="live", source_age=0.0,
            last_activity=NOW, availability="ok")
        self.assertEqual(self.check("ergo", rolling(143, 4)), (False, "5u-budget op"))
        self.assertEqual(self.check("ergo", rolling(10, 110)), (True, ""))       # rolling: the pace is 100%
        self.assertEqual(self.check("ergo", rolling(10, 111)), (False, "week boven tempo"))
        t = time.localtime(NOW)
        month_start = time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1))
        # $20.10 this month, plus $50 the month before (not counted)
        self.log.write_text(json.dumps({"invoer": 20_100_000, "cache": 0, "uitvoer": 0, "tijd": NOW - 60}) + "\n"
                            + json.dumps({"invoer": 50_000_000, "cache": 0, "uitvoer": 0, "tijd": month_start - 60}) + "\n")
        self.assertAlmostEqual(budget.month_spend(self.env, NOW), 20.1)
        self.assertEqual(self.check("ergo", rolling(10, 10)), (False, "maandbudget op"))

    def test_thresholds_from_the_config(self):
        self.conf.write_text("[budget]\nvijf_uur_max = 50\nweek_marge = 0\nzai_week_max = 40\n"
                             "max_leeftijd_min = 1\nergo_maand_usd = 5\n")
        self.assertEqual(budget.limits(self.env)["vijf_uur_max"], 50.0)
        self.assertEqual(self.check("codex", wrow("codex", 50, 1)), (False, "5u-budget op"))
        self.assertEqual(self.check("codex", wrow("codex", 1, 51)), (False, "week boven tempo"))
        self.assertEqual(self.check("zai", wrow("zai", 1, 41, week_left_h=1)), (False, "week boven 40% (reserve Hermes)"))
        self.assertEqual(self.check("claude", wrow("claude", 1, 1, kind="cache", age=120)), (False, "cijfers ouder dan 1 min"))
        self.conf.write_text("[budget]\nvijf_uur_max = \"veel\"\nweek_marge = -5\n")
        self.assertEqual(budget.limits(self.env), budget.DEFAULTS)


class KeuzeCommandTests(unittest.TestCase):
    def test_keuze_prints_json_per_reviewer(self):
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        from agentstatus import cli

        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "config.toml"
            conf.write_text("[ergo]\naan = true\n")
            env = dataclasses.replace(make_env(Path(tmp)), poortwachter_config=conf)
            rows = [wrow("codex", 90, 10), wrow("claude", 1, 1)]
            out = io.StringIO()
            with mock.patch.object(cli, "collect", return_value=rows), mock.patch.object(cli.time, "time", return_value=NOW), \
                    redirect_stdout(out):
                self.assertEqual(cli._keuze(env), 0)
        data = json.loads(out.getvalue())
        self.assertEqual([(x["key"], x["budget"], x["reden"], x["staat"]) for x in data["reviewers"]],
                         [("ergo", False, "geen cijfers", "skipped"), ("codex", False, "5u-budget op", "skipped"),
                          ("zai", False, "uit", "skipped"), ("claude", True, "", "active")])
        self.assertEqual(data["reviewers"][1]["vijf_uur"]["procent"], 90)
        self.assertEqual(data["limieten"]["vijf_uur_max"], 85.0)


class RenderTests(unittest.TestCase):
    def rows(self):
        base = [row("ergo", "ERGO", 50, 20), row("codex", "CODEX", 30, 40),
                row("claude", "CLAUDE", 10, 20), row("zai", "Z.AI", 5, 5)]
        marks = {"ergo": (1, "active"), "codex": (2, "standby"), "claude": (3, "skipped")}
        return [dataclasses.replace(s, reviewer_rank=marks[s.key][0], reviewer_state=marks[s.key][1])
                if s.key in marks else s for s in base]

    def test_superscript_in_the_last_name_cell_meter_column_unchanged(self):
        lines = strip_ansi(render(self.rows(), NOW, 60, NOW + 30, 60)).splitlines()
        body = {line.split()[0].rstrip("¹²³"): line for line in lines[2:6]}
        self.assertEqual(body["ERGO"][:8], "ERGO   ¹")
        self.assertEqual(body["CODEX"][:8], "CODEX  ²")
        self.assertEqual(body["CLAUDE"][:8], "CLAUDE ³")
        self.assertEqual(body["Z.AI"][:8], "Z.AI    ")
        self.assertEqual(len({line[8] for line in body.values()}), 1)   # meters start in one column

    def test_active_is_bold_yellow_skipped_dim(self):
        out = render(self.rows(), NOW, 60, NOW + 30, 60)
        self.assertIn("\x1b[1m\x1b[38;5;221m¹", out)
        self.assertIn("\x1b[2m", out.split("³")[0][-20:])

    def test_last_review_after_the_title_cut_at_the_width(self):
        review = "15:12 Z.ai – Ergo 5u-budget op, Codex week boven tempo"
        frame = render_frame(self.rows(), NOW, 60, NOW + 30, 62, 7, review)
        lines = [strip_ansi(line) for line in frame.split("\n")]
        self.assertEqual(len(lines), 7)
        self.assertTrue(all(len(line) == 62 for line in lines))
        self.assertTrue(lines[0].startswith(" AGENT STATUS  15:12 Z.ai – Ergo 5u-budget op"), lines[0])
        self.assertIn("refresh in", lines[-1])
        self.assertTrue(strip_ansi(render(self.rows(), NOW, 60, NOW + 30, 60)).splitlines()[0].strip() == "AGENT STATUS")

    def test_five_agents_fit_the_real_62_by_7_pane(self):
        frame = render_frame(self.rows(), NOW, 60, NOW + 30, 62, 7)
        lines = frame.split("\n")
        self.assertEqual(len(lines), 7)
        self.assertTrue(all(len(strip_ansi(line)) == 62 for line in lines))
        self.assertIn("refresh in", strip_ansi(lines[-1]))

    def test_too_little_room_cuts_rows_keeps_footer(self):
        lines = render_frame(self.rows(), NOW, 60, NOW + 30, 62, 5).split("\n")
        self.assertEqual(len(lines), 5)
        self.assertIn("refresh in", strip_ansi(lines[-1]))

    def test_cents_label(self):
        self.assertEqual(ergo.cents_label(0.16, ergo.FIVE_HOUR_BUDGET), "16/14")
        self.assertEqual(ergo.cents_label(0.614, ergo.WEEK_BUDGET), "61/461")
        self.assertEqual(ergo.cents_label(0.0, ergo.FIVE_HOUR_BUDGET), "0/14")

    def test_cents_cut_at_the_column_never_wider(self):
        ergo_row = AgentStatus(
            key="ergo", display_name="ERGO",
            five_hour=Window(115.0, None, None, reset_label="16/14"),
            weekly=Window(13.0, None, None, reset_label="61/461"),
            freshness_kind="live", source_age=0.0, last_activity=NOW, availability="ok")
        frame = render_frame([ergo_row], NOW, 60, NOW + 30, 62, 7)
        self.assertTrue(all(len(strip_ansi(line)) == 62 for line in frame.split("\n")))
        text = strip_ansi(frame)
        self.assertIn("16/14", text)
        self.assertIn("61/46", text)          # compact tier: 5 cells, cut
        wide = strip_ansi(render([ergo_row], NOW, 60, NOW + 30, 80))
        self.assertIn("61/461", wide)
        self.assertIn("LIVE", text)


if __name__ == "__main__":
    unittest.main()
