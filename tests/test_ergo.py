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

    def test_cache_writes_cost_1_25(self):
        # 1M input: 200k read from the cache, 500k written to it, 300k plain; no output
        cost = ergo.line_cost({"invoer": 1_000_000, "cache": 200_000, "cache_schrijf": 500_000, "uitvoer": 0})
        self.assertAlmostEqual(cost, 0.3 + 0.2 * 0.03 + 0.5 * 1.25)
        # nonsense never counts more than the input
        cost = ergo.line_cost({"invoer": 100, "cache": 80, "cache_schrijf": 900, "uitvoer": 0})
        self.assertAlmostEqual(cost, (80 * 0.03 + 20 * 1.25) / 1_000_000)

    def test_budgets_from_the_config(self):
        self.assertEqual(ergo.budgets(self.env), (0.35, 4.60))                 # fixed defaults
        conf = Path(self.tmp.name) / "config.toml"
        conf.write_text("[budget]\nergo_vijf_uur_usd = 0.5\nergo_week_usd = 7\n")
        env = dataclasses.replace(self.env, poortwachter_config=conf)
        self.assertEqual(ergo.budgets(env), (0.5, 7.0))
        # not per month any more: the same in February (28 days) as in January (31)
        feb = time.mktime((2027, 2, 10, 12, 0, 0, 0, 0, -1))
        self.assertEqual(ergo.poll(self.env, feb).weekly.reset_label, "0/460")

    def test_five_hour_window_starts_at_first_use_and_lasts_5h(self):
        h = 3600
        self.assertIsNone(ergo.five_hour_window([], NOW))
        self.assertEqual(ergo.five_hour_window([NOW - 2 * h, NOW - h], NOW), NOW - 2 * h)
        # a window that ended: nothing runs until the next use, which starts a new one
        self.assertIsNone(ergo.five_hour_window([NOW - 6 * h], NOW))
        self.assertEqual(ergo.five_hour_window([NOW - 11 * h, NOW - 4 * h, NOW - h], NOW), NOW - 4 * h)
        # -4.5h falls in the window of -9h (until -4h), so -1h starts the next one
        self.assertEqual(ergo.five_hour_window([NOW - 9 * h, NOW - 4.5 * h, NOW - h], NOW), NOW - h)
        self.assertIsNone(ergo.five_hour_window([NOW + 60], NOW))              # the future does not count

    def test_week_is_the_calendar_week_from_monday(self):
        monday = ergo.week_start(NOW)
        t = time.localtime(monday)
        self.assertEqual((t.tm_wday, t.tm_hour, t.tm_min), (0, 0, 0))
        self.assertTrue(monday <= NOW < monday + 8 * 86400)
        self.assertEqual(ergo.week_start(monday), monday)
        self.assertEqual(ergo.week_start(monday - 1), ergo.week_start(monday - 3 * 86400))

    def test_windows_as_budget_share_with_reset_and_marker(self):
        monday = ergo.week_start(NOW)
        self.write(
            {"invoer": 100_000, "cache": 0, "uitvoer": 0, "tijd": NOW - 3600},          # $0.10: window start
            {"invoer": 20_000, "cache": 0, "uitvoer": 0, "tijd": NOW - 60},             # $0.02
            {"invoer": 0, "cache": 0, "uitvoer": 100_000, "tijd": monday + 1},          # $0.30, week only
            {"invoer": 9_000_000, "cache": 0, "uitvoer": 0, "tijd": monday - 1},        # last week
        )
        status = ergo.poll(self.env, NOW)
        five, week = status.five_hour, status.weekly
        five_budget, week_budget = ergo.budgets(self.env)
        self.assertAlmostEqual(five.used_percent, 0.12 / five_budget * 100)
        self.assertEqual((five.resets_at, five.nominal_minutes), (NOW - 3600 + 5 * 3600, 300))
        self.assertAlmostEqual(week.used_percent, 0.42 / week_budget * 100)
        self.assertEqual(week.resets_at, ergo.week_start(monday + 8 * 86400))
        self.assertEqual(five.reset_label, "12/35")     # cents spent/budget
        self.assertEqual(five.reset_label_alt, None)
        self.assertEqual(week.reset_label, "42/460")
        self.assertEqual(week.reset_label_alt, "0,4/4,6")   # dollars, when the cents do not fit
        self.assertEqual(status.freshness_kind, "live")
        self.assertEqual(status.last_activity, NOW - 60)
        # the reset column keeps the cents, the white marker shows the elapsed share
        text, _, elapsed = time_budget(five, NOW)
        self.assertEqual(text, "12/35")
        self.assertAlmostEqual(elapsed, 20.0)
        text, _, elapsed = time_budget(week, NOW)
        self.assertEqual(text, "42/460")
        self.assertAlmostEqual(elapsed, (NOW - monday) / (week.resets_at - monday) * 100, places=3)

    def test_no_window_running_is_0_without_marker(self):
        self.write({"invoer": 100_000, "cache": 0, "uitvoer": 0, "tijd": NOW - 6 * 3600})
        five = ergo.poll(self.env, NOW).five_hour
        self.assertEqual((five.used_percent, five.resets_at, five.reset_label), (0.0, None, "0/35"))
        self.assertEqual(time_budget(five, NOW)[2], None)

    def test_label_without_reset_has_no_marker(self):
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
        self.assertEqual(self.states(), {"ergo": (1, "active"), "codex": (3, "standby"),
                                         "claude": (5, "standby"), "zai": (None, None)})

    def test_ergo_off_by_default_then_codex(self):
        self.conf.write_text("[codex]\nmodel = \"x\"\n")
        self.assertEqual(self.states()["ergo"], (1, "skipped"))
        self.assertEqual(self.states()["codex"], (3, "active"))

    def test_zai_gets_4_once_on_and_comes_before_claude_5(self):
        self.conf.write_text("[zai]\naan = true\n")
        rows = [row("codex", "CODEX", 90, 40), row("claude", "CLAUDE", 10, 20), row("zai", "Z.AI", 5, 5)]
        self.assertEqual(self.states(rows), {"codex": (3, "skipped"), "zai": (4, "active"), "claude": (5, "standby")})

    def test_out_of_budget_and_error_are_skipped(self):
        self.conf.write_text("[ergo]\naan = true\n")
        rows = [row("ergo", "ERGO", 30, 20), row("codex", "CODEX", 90, 40),
                row("claude", "CLAUDE", availability="error")]
        self.assertEqual(self.states(rows), {"ergo": (1, "active"), "codex": (3, "skipped"),
                                             "claude": (5, "skipped")})
        marked = {s.key: s.reviewer_reason for s in reviewers.annotate(rows, self.env, NOW)}
        self.assertIsNone(marked["ergo"])
        self.assertEqual(marked["codex"], "5u-budget op")
        self.assertEqual(marked["claude"], "cijfers niet leesbaar")

    def test_ergo_over_its_5h_window_is_skipped_its_week_is_not(self):
        self.conf.write_text("[ergo]\naan = true\n")
        rows = [row("ergo", "ERGO", 143, 4), row("codex", "CODEX", 30, 40)]
        self.assertEqual(self.states(rows), {"ergo": (1, "skipped"), "codex": (3, "active")})
        rows = [row("ergo", "ERGO", 10, 400), row("codex", "CODEX", 30, 40)]
        self.assertEqual(self.states(rows), {"ergo": (1, "active"), "codex": (3, "standby")})

    def test_reserve_off_and_missing_row(self):
        self.conf.write_text("[ergo]\naan = true\n[claude]\nreserve = false\n")
        rows = [row("claude", "CLAUDE", 1, 1), row("codex", "CODEX", 10, 1)]
        self.assertEqual(self.states(rows), {"codex": (3, "active"), "claude": (5, "skipped")})

    def test_choice_names_every_reviewer_in_order_with_its_reason(self):
        self.conf.write_text("[ergo]\naan = true\n")
        c = reviewers.choice([row("codex", "CODEX", 90, 40)], self.env, NOW)
        self.assertEqual([(x["key"], x["staat"], x["reden"]) for x in c],
                         [("ergo", "skipped", "geen cijfers"), ("claude_api", "skipped", "uit"),
                          ("codex", "skipped", "5u-budget op"),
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


class RotationTests(unittest.TestCase):
    """[keuze] volgorde_modus: "vast" or "rotatie" (Ergo first, Claude API / Codex / Z.ai by longest
    without a review, Claude last), ended by rotatie_tot."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conf = Path(self.tmp.name) / "config.toml"
        self.log = Path(self.tmp.name) / "uitslagen.jsonl"
        self.env = dataclasses.replace(make_env(Path(self.tmp.name)), poortwachter_config=self.conf,
                                       poortwachter_verdicts=self.log)
        self.on = "[ergo]\naan = true\n[claude_api]\naan = true\n[zai]\naan = true\n"

    def tearDown(self):
        self.tmp.cleanup()

    def verdicts(self, *who_ago):
        self.log.write_text("".join(json.dumps({"tijd": NOW - ago, "keuze": {"door": who}}) + "\n"
                                    for who, ago in who_ago) + "kapot\n")

    def test_default_and_unknown_mode_are_fixed(self):
        self.conf.write_text(self.on)
        self.assertEqual(reviewers.mode(self.env, NOW)["modus"], "vast")
        self.assertEqual(reviewers.order(self.env, NOW), reviewers.ORDER)
        self.conf.write_text(self.on + "[keuze]\nvolgorde_modus = \"willekeurig\"\n")
        self.assertEqual(reviewers.order(self.env, NOW), reviewers.ORDER)

    def test_rotation_never_reviewed_keeps_the_fixed_order(self):
        self.conf.write_text(self.on + "[keuze]\nvolgorde_modus = \"rotatie\"\n")
        self.assertEqual(reviewers.order(self.env, NOW), ("ergo", "claude_api", "codex", "zai", "claude"))

    def test_rotation_longest_without_a_review_first(self):
        self.conf.write_text(self.on + "[keuze]\nvolgorde_modus = \"rotatie\"\nrotatie_tot = \"2099-01-20\"\n")
        self.verdicts(("claude_api", 300), ("codex", 600), ("zai", 60), ("claude_api", 30), ("ergo", 10))
        self.assertEqual(reviewers.order(self.env, NOW), ("ergo", "codex", "zai", "claude_api", "claude"))
        self.assertEqual(reviewers.last_reviews(self.env)["claude_api"], NOW - 30)
        self.verdicts(("codex", 600), ("zai", 60))           # Claude API never: it is first
        self.assertEqual(reviewers.order(self.env, NOW), ("ergo", "claude_api", "codex", "zai", "claude"))

    def test_rotation_ranks_and_skips_who_may_not_review(self):
        self.conf.write_text(self.on + "[keuze]\nvolgorde_modus = \"rotatie\"\n")
        self.verdicts(("claude_api", 30), ("codex", 600), ("zai", 300))
        rows = [row("ergo", "ERGO", 143, 4), row("codex", "CODEX", 90, 40), row("zai", "Z.AI", 5, 5),
                row("claude", "CLAUDE", 1, 1)]
        c = reviewers.choice(rows, self.env, NOW)
        self.assertEqual([(x["key"], x["rang"], x["staat"]) for x in c],
                         [("ergo", 1, "skipped"), ("codex", 2, "skipped"), ("zai", 3, "active"),
                          ("claude_api", 4, "standby"), ("claude", 5, "standby")])

    def test_rotation_ends_after_its_date(self):
        until = time.strftime("%Y-%m-%d", time.localtime(NOW - 86400))
        self.conf.write_text(self.on + f"[keuze]\nvolgorde_modus = \"rotatie\"\nrotatie_tot = \"{until}\"\n")
        self.verdicts(("claude_api", 30))
        m = reviewers.mode(self.env, NOW)
        self.assertEqual((m["modus"], m["ingesteld"], m["tot"]), ("vast", "rotatie", until))
        self.assertEqual(reviewers.order(self.env, NOW), reviewers.ORDER)
        today = time.strftime("%Y-%m-%d", time.localtime(NOW))     # the end date itself still rotates
        self.conf.write_text(self.on + f"[keuze]\nvolgorde_modus = \"rotatie\"\nrotatie_tot = {today}\n")
        self.assertEqual(reviewers.mode(self.env, NOW)["modus"], "rotatie")


def wrow(key, five, week, week_left_h=84.0, kind="live", age=0.0, availability="ok"):
    """A row with a weekly window that resets in ``week_left_h`` hours (84 h: half the week elapsed)."""
    return AgentStatus(
        key=key, display_name=key.upper(),
        five_hour=None if five is None else Window(five, NOW + 3600, 300),
        weekly=None if week is None else Window(week, NOW + week_left_h * 3600, 10080),
        freshness_kind=kind, source_age=age, last_activity=NOW, availability=availability)


class BudgetRuleTests(unittest.TestCase):
    """The rule with simulated figures: 5h < 85%, week <= elapsed + 10, Z.ai week <= 70, figures known
    and at most 15 minutes old; Ergo only 5h < 85% of $0.28, day < $2 and month < $20."""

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

    def rolling(self, five, week, kind="live", age=0.0):
        return AgentStatus(
            key="ergo", display_name="ERGO", five_hour=Window(five, None, None, reset_label="1/14"),
            weekly=Window(week, None, None, reset_label="1/461"), freshness_kind=kind, source_age=age,
            last_activity=NOW, availability="ok")

    def spend(self, *entries):
        """Ergo's log with ``(dollars, time)`` lines ($1 = 1M input tokens)."""
        self.log.write_text("".join(json.dumps({"invoer": round(usd * 1_000_000), "cache": 0, "uitvoer": 0,
                                                "tijd": tijd}) + "\n" for usd, tijd in entries))

    def test_ergo_5h_below_100_week_information_only(self):
        # its own 5h budget, not a provider's limit: up to 100% (the others stop at 85%);
        # the week does not count, nor the age of the figures
        self.assertEqual(self.check("ergo", self.rolling(99.9, 4)), (True, ""))
        self.assertEqual(self.check("ergo", self.rolling(100, 4)), (False, "5u-budget op"))
        self.assertEqual(self.check("codex", wrow("codex", 85, 10)), (False, "5u-budget op"))
        self.assertEqual(self.check("ergo", self.rolling(10, 400)), (True, ""))
        self.assertEqual(self.check("ergo", self.rolling(None, None, kind="cache", age=3600)), (True, ""))
        self.assertEqual(self.check("ergo", None), (False, "geen cijfers"))

    def test_ergo_month_below_20(self):
        t = time.localtime(NOW)
        month_start = time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1))
        day_start = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
        self.assertGreater(day_start - month_start, 86400)       # NOW is not on the 1st
        # $19.90 earlier this month, $50 the month before (not counted)
        self.spend((19.9, month_start + 60), (50, month_start - 60))
        self.assertAlmostEqual(budget.month_spend(self.env, NOW), 19.9)
        self.assertEqual(self.check("ergo", self.rolling(10, 10)), (True, ""))
        self.spend((19.9, month_start + 60), (0.2, NOW - 60))
        self.assertEqual(self.check("ergo", self.rolling(10, 10)), (False, "maandbudget op"))

    def test_ergo_day_below_2(self):
        t = time.localtime(NOW)
        day_start = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
        # $1.90 today, $5 yesterday (not counted for the day)
        self.spend((1.9, day_start + 1), (5, day_start - 60))
        self.assertAlmostEqual(budget.day_spend(self.env, NOW), 1.9)
        self.assertEqual(self.check("ergo", self.rolling(10, 10)), (True, ""))
        self.spend((1.9, day_start + 1), (0.1, NOW - 1))
        self.assertEqual(self.check("ergo", self.rolling(10, 10)), (False, "dagbudget op"))

    def test_thresholds_from_the_config(self):
        self.conf.write_text("[budget]\nvijf_uur_max = 50\nweek_marge = 0\nzai_week_max = 40\n"
                             "max_leeftijd_min = 1\nergo_maand_usd = 5\nergo_dag_usd = 0.5\n")
        self.assertEqual(budget.limits(self.env)["vijf_uur_max"], 50.0)
        self.assertEqual(self.check("codex", wrow("codex", 50, 1)), (False, "5u-budget op"))
        self.assertEqual(self.check("codex", wrow("codex", 1, 51)), (False, "week boven tempo"))
        self.assertEqual(self.check("zai", wrow("zai", 1, 41, week_left_h=1)), (False, "week boven 40% (reserve Hermes)"))
        self.assertEqual(self.check("claude", wrow("claude", 1, 1, kind="cache", age=120)), (False, "cijfers ouder dan 1 min"))
        self.spend((0.5, NOW - 1))
        self.assertEqual(self.check("ergo", self.rolling(1, 1)), (False, "dagbudget op"))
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
                         [("ergo", False, "geen cijfers", "skipped"), ("claude_api", True, "uit", "skipped"),
                          ("codex", False, "5u-budget op", "skipped"),
                          ("zai", False, "uit", "skipped"), ("claude", True, "", "active")])
        self.assertEqual(data["reviewers"][2]["vijf_uur"]["procent"], 90)
        self.assertEqual(data["limieten"]["vijf_uur_max"], 85.0)
        self.assertEqual((data["modus"], data["rotatie_tot"], data["volgende"]), ("vast", None, "claude"))
        self.assertEqual(data["volgorde"], ["ergo", "claude_api", "codex", "zai", "claude"])

    def test_keuze_shows_the_rotation_and_who_is_next(self):
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        from agentstatus import cli

        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "config.toml"
            conf.write_text("[ergo]\naan = true\n[claude_api]\naan = true\n[zai]\naan = true\n"
                            "[keuze]\nvolgorde_modus = \"rotatie\"\nrotatie_tot = \"2099-01-20\"\n")
            log = Path(tmp) / "uitslagen.jsonl"
            log.write_text(json.dumps({"tijd": NOW - 10, "keuze": {"door": "claude_api"}}) + "\n"
                           + json.dumps({"tijd": NOW - 500, "keuze": {"door": "zai"}}) + "\n")
            env = dataclasses.replace(make_env(Path(tmp)), poortwachter_config=conf, poortwachter_verdicts=log)
            rows = [wrow("codex", 10, 10), wrow("zai", 5, 5), wrow("claude", 1, 1)]
            out = io.StringIO()
            with mock.patch.object(cli, "collect", return_value=rows), mock.patch.object(cli.time, "time", return_value=NOW), \
                    redirect_stdout(out):
                self.assertEqual(cli._keuze(env), 0)
        data = json.loads(out.getvalue())
        self.assertEqual((data["modus"], data["rotatie_tot"]), ("rotatie", "2099-01-20"))
        self.assertEqual(data["volgorde"], ["ergo", "codex", "zai", "claude_api", "claude"])
        self.assertEqual(data["volgende"], "codex")                # Ergo has no figures; Codex never reviewed
        self.assertEqual(data["laatste_review"]["claude_api"], NOW - 10)


class RenderTests(unittest.TestCase):
    def rows(self):
        base = [row("ergo", "ERGO", 50, 20), row("codex", "CODEX", 30, 40),
                row("claude", "CLAUDE", 10, 20), row("zai", "Z.AI", 5, 5)]
        marks = {"ergo": (1, "active"), "codex": (2, "standby"), "zai": (3, "standby"), "claude": (4, "skipped")}
        return [dataclasses.replace(s, reviewer_rank=marks[s.key][0], reviewer_state=marks[s.key][1])
                if s.key in marks else s for s in base]

    def test_superscript_in_the_last_name_cell_meter_column_unchanged(self):
        lines = strip_ansi(render(self.rows(), NOW, 60, NOW + 30, 60)).splitlines()
        body = {line.split()[0].rstrip("¹²³⁴"): line for line in lines[2:6]}
        self.assertEqual(body["ERGO"][:8], "ERGO   ¹")
        self.assertEqual(body["CODEX"][:8], "CODEX  ²")
        self.assertEqual(body["Z.AI"][:8], "Z.AI   ³")
        self.assertEqual(body["CLAUDE"][:8], "CLAUDE ⁴")
        self.assertEqual(len({line[8] for line in body.values()}), 1)   # meters start in one column

    def test_active_is_bold_yellow_skipped_dim(self):
        out = render(self.rows(), NOW, 60, NOW + 30, 60)
        self.assertIn("\x1b[1m\x1b[38;5;221m¹", out)
        self.assertIn("\x1b[2m", out.split("⁴")[0][-20:])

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

    def test_cents_and_dollars_labels(self):
        self.assertEqual(ergo.cents_label(0.04, 0.35), "4/35")
        self.assertEqual(ergo.cents_label(0.614, 4.60), "61/460")
        self.assertEqual(ergo.cents_label(0.0, 0.35), "0/35")
        self.assertEqual(ergo.dollars_label(0.33, 4.60), "0,3/4,6")
        self.assertEqual(ergo.dollars_label(12.34, 4.60), "12,3/4,6")

    def ergo_row(self, five_label, week_label, week_alt):
        return AgentStatus(
            key="ergo", display_name="ERGO",
            five_hour=Window(115.0, None, None, reset_label=five_label),
            weekly=Window(13.0, None, None, reset_label=week_label, reset_label_alt=week_alt),
            freshness_kind="live", source_age=0.0, last_activity=NOW, availability="ok")

    def test_week_in_dollars_when_the_cents_do_not_fit_nothing_cut(self):
        rows = [self.ergo_row("4/35", "33/460", "0,3/4,6"), row("codex", "CODEX", 30, 40)]
        frame = render_frame(rows, NOW, 60, NOW + 30, 62, 7)     # the real pane: compact, 5 cells
        lines = [strip_ansi(line) for line in frame.split("\n")]
        self.assertTrue(all(len(line) == 62 for line in lines))
        ergo_line = next(line for line in lines if line.startswith(" ERGO") or line.startswith("ERGO"))
        self.assertIn("4/35", ergo_line)
        self.assertIn("0,3/4,6", ergo_line)                       # whole, the column widened
        self.assertNotIn("33/46", ergo_line)
        self.assertIn("LIVE", ergo_line)
        wide = strip_ansi(render(rows, NOW, 60, NOW + 30, 80))   # full tier: 6 cells, the cents fit
        self.assertIn("33/460", wide)

    def test_a_long_5h_label_widens_the_column_too(self):
        rows = [self.ergo_row("123/35", "33/460", "0,3/4,6")]
        for width in (62, 80, 120):
            text = strip_ansi(render(rows, NOW, 60, NOW + 30, width))
            self.assertIn("123/35", text)
            self.assertTrue(("33/460" in text) or ("0,3/4,6" in text))


if __name__ == "__main__":
    unittest.main()
