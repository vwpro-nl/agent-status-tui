import dataclasses
import datetime as dt
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _fixtures as fx
from agentstatus import poll as poll_mod
from agentstatus.adapters import zai
from agentstatus.render import render

FAKE_KEY = "fake-zai-key-for-tests-0123456789"
NOW = dt.datetime(2026, 11, 15, 13, 20, 0).timestamp()  # local time, mid-month
RESET_5H_MS = int((NOW + 2 * 3600) * 1000)
RESET_WEEK_MS = int((NOW + 4 * 86400) * 1000)
RESET_MCP_MS = int((NOW + 15 * 86400) * 1000)


def envelope(data, *, code=200, success=True, msg="Operation successful"):
    return {"code": code, "msg": msg, "success": success, "data": data}


FULL_QUOTA = envelope({
    "level": "lite",
    "limits": [
        {"type": "TOKENS_LIMIT", "unit": 3, "number": 5, "usage": 1000, "currentValue": 120,
         "remaining": 880, "percentage": 12, "nextResetTime": RESET_5H_MS},
        {"type": "TOKENS_LIMIT", "unit": 6, "number": 1, "usage": 5000, "currentValue": 1000,
         "remaining": 4000, "percentage": 20, "nextResetTime": RESET_WEEK_MS},
        {"type": "TIME_LIMIT", "unit": 5, "number": 1, "usage": 100, "currentValue": 3,
         "remaining": 97, "percentage": 3, "nextResetTime": RESET_MCP_MS},
    ],
})

PERCENT_ONLY_QUOTA = envelope({
    "level": "lite",
    "limits": [
        {"type": "TOKENS_LIMIT", "number": 5, "percentage": 7, "nextResetTime": RESET_5H_MS},
        {"type": "TOKENS_LIMIT", "number": 1, "percentage": 41, "nextResetTime": RESET_WEEK_MS},
        {"type": "TIME_LIMIT", "percentage": 0},
    ],
})


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class FakeOpener:
    """Stands in for the adapter's urllib opener; records every request."""

    def __init__(self, handler):
        self.handler = handler
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        result = self.handler(request)
        if isinstance(result, BaseException):
            raise result
        return FakeResponse(json.dumps(result).encode())


def route(quota=FULL_QUOTA):
    def handler(request):
        parsed = urllib.parse.urlparse(request.full_url)
        if parsed.path == zai.QUOTA_PATH:
            return quota
        raise AssertionError(f"unexpected request: {parsed.path}")
    return handler


def http_error(code):
    return urllib.error.HTTPError(zai.API_BASE, code, "error", {}, None)


def fake_secret_tool(returncode=0, stdout=FAKE_KEY + "\n"):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, returncode, stdout.encode(), b"")
    return run, calls


class ZaiTestCase(unittest.TestCase):
    def setUp(self):
        zai.reset_state()
        self.addCleanup(zai.reset_state)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dataclasses.replace(fx.make_env(Path(self.tmp.name)), zai_enabled=True)
        self.secret_run, self.secret_calls = fake_secret_tool()
        self.enterContext(mock.patch.object(zai.subprocess, "run", side_effect=self.secret_run))
        self.enterContext(mock.patch.object(zai.shutil, "which", return_value="/usr/bin/secret-tool"))

    def use_opener(self, handler):
        opener = FakeOpener(handler)
        self.enterContext(mock.patch.object(zai, "_OPENER", opener))
        return opener

    def rendered(self, status):
        return fx.strip_ansi(render([status], NOW, 60, NOW + 30, 80))


class QuotaParsingTests(ZaiTestCase):
    def test_full_response_maps_5h_and_weekly_and_ignores_mcp(self):
        five, week, level = zai.parse_quota(FULL_QUOTA["data"])
        self.assertEqual(five.used_percent, 12.0)
        self.assertEqual(five.resets_at, RESET_5H_MS / 1000)
        self.assertEqual(five.nominal_minutes, 300)
        self.assertEqual(week.used_percent, 20.0)
        self.assertEqual(week.resets_at, RESET_WEEK_MS / 1000)
        self.assertEqual(week.nominal_minutes, 10080)   # the TIME_LIMIT (MCP) entry is not a window
        self.assertEqual(level, "lite")

    def test_percentage_only_variant(self):
        five, week, _level = zai.parse_quota(PERCENT_ONLY_QUOTA["data"])
        self.assertEqual(five.used_percent, 7.0)
        self.assertEqual(week.used_percent, 41.0)

    def test_credit_limit_variant_without_mcp_entry(self):
        # Shape seen live on the Lite plan: CREDIT_LIMIT windows, no MCP entry.
        data = {"level": "lite", "limits": [
            {"type": "CREDIT_LIMIT", "unit": 3, "number": 5, "usage": 2000, "currentValue": 100,
             "remaining": 1900, "percentage": 5, "nextResetTime": RESET_5H_MS},
            {"type": "CREDIT_LIMIT", "unit": 6, "number": 1, "usage": 10000, "currentValue": 100,
             "remaining": 9900, "percentage": 1, "nextResetTime": RESET_WEEK_MS},
        ]}
        five, week, level = zai.parse_quota(data)
        self.assertEqual((five.used_percent, five.resets_at), (5.0, RESET_5H_MS / 1000))
        self.assertEqual((week.used_percent, week.resets_at), (1.0, RESET_WEEK_MS / 1000))
        self.assertEqual(level, "lite")

    def test_window_order_in_the_list_does_not_matter(self):
        data = {"limits": list(reversed(FULL_QUOTA["data"]["limits"]))}
        five, week, _level = zai.parse_quota(data)
        self.assertEqual(five.used_percent, 12.0)
        self.assertEqual(week.used_percent, 20.0)

    def test_percentage_computed_from_counts_when_missing(self):
        data = {"limits": [{"type": "TOKENS_LIMIT", "number": 5, "usage": 200, "currentValue": 50}]}
        five, week, _level = zai.parse_quota(data)
        self.assertEqual(five.used_percent, 25.0)
        self.assertIsNone(five.resets_at)
        self.assertIsNone(week)

    def test_single_token_window_without_number_is_the_5h_window(self):
        data = {"limits": [{"type": "TOKENS_LIMIT", "percentage": 9, "nextResetTime": RESET_5H_MS}]}
        five, week, _level = zai.parse_quota(data)
        self.assertEqual(five.used_percent, 9.0)
        self.assertIsNone(week)

    def test_window_without_percentage_or_reset_is_not_fabricated(self):
        data = {"limits": [{"type": "TOKENS_LIMIT", "number": 5}]}
        five, _week, _level = zai.parse_quota(data)
        self.assertIsNone(five)

    def test_malformed_quota_raises_a_fixed_error(self):
        for data in (None, [], {"limits": "x"}):
            with self.subTest(data=data):
                with self.assertRaises(zai.ZaiError):
                    zai.parse_quota(data)


class OneRowTests(ZaiTestCase):
    """Z.AI has the same one-row shape as CLAUDE and CODEX (TASK: no usage line)."""

    def test_one_quota_request_per_fetch_and_no_model_usage(self):
        opener = self.use_opener(route())
        status = zai.poll(self.env, NOW)
        self.assertEqual(status.availability, "ok")
        self.assertEqual([r.full_url for r in opener.requests], [zai.API_BASE + zai.QUOTA_PATH])
        self.assertFalse(hasattr(zai, "MODEL_USAGE_PATH"))
        self.assertFalse(hasattr(status, "note"))

    def test_rendered_row_is_a_single_line(self):
        self.use_opener(route())
        status = zai.poll(self.env, NOW)
        lines = [l for l in self.rendered(status).splitlines() if l.strip()]
        zai_lines = [l for l in lines if "Z.AI" in l]
        self.assertEqual(len(zai_lines), 1)
        self.assertNotIn("today", self.rendered(status))
        self.assertNotIn("req", self.rendered(status))
        # title, header, one row, footer
        self.assertEqual(len(lines), 4)


class PollingAndErrorTests(ZaiTestCase):
    def test_request_uses_the_raw_key_without_bearer(self):
        opener = self.use_opener(route())
        zai.poll(self.env, NOW)
        for request in opener.requests:
            self.assertEqual(request.get_header("Authorization"), FAKE_KEY)
            self.assertEqual(request.get_header("Accept-language"), "en-US,en")
            self.assertEqual(request.get_method(), "GET")

    def test_key_is_read_through_secret_tool_with_no_key_in_argv(self):
        self.use_opener(route())
        zai.poll(self.env, NOW)
        self.assertEqual(self.secret_calls, [list(zai.KEY_COMMAND)])
        self.assertNotIn(FAKE_KEY, " ".join(self.secret_calls[0]))

    def test_success_row_is_live_with_both_windows(self):
        self.use_opener(route())
        status = zai.poll(self.env, NOW)
        self.assertEqual(status.freshness_kind, "live")
        self.assertEqual(status.five_hour.used_percent, 12.0)
        self.assertEqual(status.weekly.used_percent, 20.0)
        text = self.rendered(status)
        self.assertIn("Z.AI", text)
        self.assertIn("12%", text)
        self.assertIn("20%", text)
        self.assertIn("LIVE", text)

    def test_polls_at_most_once_per_interval_and_reuses_the_result(self):
        opener = self.use_opener(route())
        zai.poll(self.env, NOW)
        status = zai.poll(self.env, NOW + 120)
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(status.freshness_kind, "cache")
        self.assertEqual(status.source_age, 120)
        zai.poll(self.env, NOW + zai.POLL_SECONDS)
        self.assertEqual(len(opener.requests), 2)
        self.assertGreaterEqual(zai.POLL_SECONDS, 300)

    def test_429_backs_off_and_keeps_last_good_values_stale(self):
        responses = {"fail": False}

        def handler(request):
            if responses["fail"]:
                return http_error(429)
            return route()(request)
        opener = self.use_opener(handler)
        zai.poll(self.env, NOW)
        responses["fail"] = True
        later = NOW + zai.POLL_SECONDS
        status = zai.poll(self.env, later)
        self.assertEqual(status.availability, "stale")
        self.assertEqual(status.five_hour.used_percent, 12.0)
        self.assertIn("429", status.detail)
        text = self.rendered(status)
        self.assertIn("12%", text)                       # last good values stay in the row
        self.assertNotIn("429", text)                    # the error text is not drawn
        count = len(opener.requests)
        # No request again before the back-off (at least 3 minutes) has passed.
        self.assertGreaterEqual(zai.BACKOFF_429_SECONDS, 180)
        zai.poll(self.env, later + zai.BACKOFF_429_SECONDS - 1)
        self.assertEqual(len(opener.requests), count)
        zai.poll(self.env, later + zai.BACKOFF_429_SECONDS)
        self.assertGreater(len(opener.requests), count)

    def test_success_false_shows_a_short_error(self):
        self.use_opener(lambda r: envelope(None, code=500, success=False, msg="Plan expired"))
        status = zai.poll(self.env, NOW)
        self.assertEqual(status.availability, "error")
        self.assertIsNone(status.five_hour)
        self.assertIn("API error 500: Plan expired", status.detail)
        self.assertIn("ERR", self.rendered(status))

    def test_code_1001_is_an_auth_problem(self):
        self.use_opener(lambda r: envelope(None, code=1001, success=False, msg="x"))
        status = zai.poll(self.env, NOW)
        self.assertIn("auth failed or no active plan", status.detail)

    def test_http_401_is_reported_with_its_status(self):
        self.use_opener(lambda r: http_error(401))
        status = zai.poll(self.env, NOW)
        self.assertIn("HTTP 401", status.detail)

    def test_unreachable_api(self):
        self.use_opener(lambda r: urllib.error.URLError("Name or service not known"))
        status = zai.poll(self.env, NOW)
        self.assertEqual(status.availability, "error")
        self.assertIn("API unreachable", status.detail)
        self.assertNotIn("Name or service", status.detail)

    def test_malformed_json(self):
        class BadOpener(FakeOpener):
            def open(self, request, timeout=None):
                return FakeResponse(b"<html>")
        self.enterContext(mock.patch.object(zai, "_OPENER", BadOpener(None)))
        status = zai.poll(self.env, NOW)
        self.assertIn("malformed API response", status.detail)

    def test_missing_key_in_keyring(self):
        run, _calls = fake_secret_tool(returncode=1, stdout="")
        self.enterContext(mock.patch.object(zai.subprocess, "run", side_effect=run))
        opener = self.use_opener(route())
        status = zai.poll(self.env, NOW)
        self.assertIn("no Z.ai key in keyring", status.detail)
        self.assertEqual(opener.requests, [])
        # no key on this device is not a failure: its own state, rendered as "geen sleutel"
        self.assertEqual(status.availability, "no-key")
        frame = render([status], NOW, 60, NOW + 60, 120)
        self.assertIn("geen sleutel", frame)
        self.assertNotIn("ERR", frame)

    def test_other_errors_stay_err(self):
        self.use_opener(lambda r: http_error(503))
        status = zai.poll(self.env, NOW)
        self.assertEqual(status.availability, "error")

    def test_stale_window_whose_reset_has_passed_is_dropped(self):
        self.use_opener(route())
        zai.poll(self.env, NOW)
        self.use_opener(lambda r: http_error(503))
        status = zai.poll(self.env, NOW + 3 * 3600)
        self.assertEqual(status.availability, "stale")
        self.assertIsNone(status.five_hour)          # its reset was 2h after NOW
        self.assertEqual(status.weekly.used_percent, 20.0)

    def test_redirects_are_never_followed(self):
        handler = zai._NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere"))

    def test_disabled_env_is_not_detected(self):
        env = dataclasses.replace(self.env, zai_enabled=False)
        self.assertFalse(zai.detect(env).ever_used)


class KeyNeverLeaksTests(ZaiTestCase):
    """The key may appear only in the Authorization header."""

    def _assert_clean(self, status, logs):
        texts = [status.detail or "", self.rendered(status), repr(status)]
        texts.extend(logs)
        for text in texts:
            self.assertNotIn(FAKE_KEY, text)
            self.assertNotIn(FAKE_KEY[:12], text)

    def _poll_with(self, handler, now=NOW):
        self.use_opener(handler)
        with self.assertLogs(level="DEBUG") as captured:
            logging.getLogger().debug("probe")  # assertLogs needs at least one record
            status = zai.poll(self.env, now)
        return status, [r.getMessage() for r in captured.records]

    def test_success_path(self):
        self._assert_clean(*self._poll_with(route()))

    def test_server_message_echoing_the_key_is_withheld(self):
        status, logs = self._poll_with(
            lambda r: envelope(None, code=500, success=False, msg=f"bad key {FAKE_KEY}"))
        self.assertIn("message withheld", status.detail)
        self._assert_clean(status, logs)

    def test_error_paths(self):
        for handler in (lambda r: http_error(401), lambda r: http_error(429),
                        lambda r: urllib.error.URLError(FAKE_KEY), lambda r: OSError(FAKE_KEY)):
            zai.reset_state()
            with self.subTest(handler=handler):
                self._assert_clean(*self._poll_with(handler))

    def test_zai_error_text_never_contains_the_key(self):
        self.use_opener(lambda r: urllib.error.URLError(FAKE_KEY))
        with self.assertRaises(zai.ZaiError) as caught:
            zai.fetch(NOW)
        self.assertNotIn(FAKE_KEY, str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_full_collect_and_render(self):
        self.use_opener(route())
        rows = poll_mod.collect(self.env, NOW)
        out = render(rows, NOW, 60, NOW + 30, 80)
        self.assertNotIn(FAKE_KEY, out)
        self.assertIn("Z.AI", fx.strip_ansi(out))


if __name__ == "__main__":
    unittest.main()
