"""Keepalive's Z.ai ping, activity check and observation -- with a fake key
and a stubbed HTTP layer; the real keyring and API are never reached."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agentstatus import doctor
from agentstatus.keepalive import cli as keepalive_cli
from agentstatus.keepalive import observe
from agentstatus.keepalive import zai
from agentstatus.keepalive.core import ACTION_PING, ACTION_SKIP, KeepaliveAgent
from agentstatus.keepalive.providers import ZaiKeepalive

from _fixtures import block_real_zai_key

UTC = dt.timezone.utc
FAKE_KEY = "fake-zai-key-0123456789"
_ZAI_GUARD = block_real_zai_key()


def setUpModule():
    _ZAI_GUARD.start()


def tearDownModule():
    _ZAI_GUARD.stop()


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    """Records requests; answers with a JSON body or raises an HTTPError."""

    def __init__(self, body=None, status=200):
        self.body, self.status, self.requests = body, status, []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        raw = json.dumps(self.body).encode()
        if self.status != 200:
            raise urllib.error.HTTPError(request.full_url, self.status, "x", {}, io.BytesIO(raw))
        return _Response(raw)


def _quota(five_reset_ms=None, five_pct=0, week_pct=3):
    five = {"type": "CREDIT_LIMIT", "unit": 3, "number": 5, "percentage": five_pct}
    if five_reset_ms is not None:
        five["nextResetTime"] = five_reset_ms
    week = {"type": "CREDIT_LIMIT", "unit": 6, "number": 1, "percentage": week_pct,
            "nextResetTime": 1_900_000_000_000}
    return {"code": 200, "success": True, "data": {"limits": [five, week, {"type": "TIME_LIMIT"}]}}


class ChatPingRequestTests(unittest.TestCase):
    def test_request_is_minimal_and_goes_to_the_coding_endpoint(self):
        opener = _Opener({"choices": [{"finish_reason": "length"}], "usage": {"total_tokens": 9}})
        with patch.object(zai, "read_key", return_value=FAKE_KEY), patch.object(zai, "_OPENER", opener):
            zai.chat_ping()
        request, timeout = opener.requests[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "https://api.z.ai/api/coding/paas/v4/chat/completions")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {FAKE_KEY}")
        body = json.loads(request.data)
        self.assertEqual(body, {
            "model": "glm-5.3-flash",
            "messages": [{"role": "user", "content": "OK"}],
            "max_tokens": 1,
            "reasoning_effort": "low",
            "stream": False,
        })
        self.assertNotIn("tools", body)
        self.assertEqual([m["role"] for m in body["messages"]], ["user"])  # no system prompt
        self.assertLessEqual(timeout, zai.PING_TIMEOUT)

    def test_a_body_without_choices_is_a_failure(self):
        opener = _Opener({"error": {"code": "1211", "message": "Unknown model"}})
        with patch.object(zai, "read_key", return_value=FAKE_KEY), patch.object(zai, "_OPENER", opener):
            with self.assertRaises(zai.ZaiError) as caught:
                zai.chat_ping()
        self.assertEqual(caught.exception.text, "API error 1211: Unknown model")

    def test_http_errors_name_status_and_code_but_never_the_key(self):
        opener = _Opener({"error": {"code": "1308", "message": f"quota used up for {FAKE_KEY}"}}, status=429)
        with patch.object(zai, "read_key", return_value=FAKE_KEY), patch.object(zai, "_OPENER", opener):
            with self.assertRaises(zai.ZaiError) as caught:
                zai.chat_ping()
        self.assertEqual(caught.exception.text, "HTTP 429: rate limited or quota used up (code 1308)")
        self.assertNotIn(FAKE_KEY, caught.exception.text)

    def test_unreachable_api_gives_a_fixed_text(self):
        class Broken:
            def open(self, request, timeout=None):
                raise OSError(f"connection reset while sending {FAKE_KEY}")

        with patch.object(zai, "read_key", return_value=FAKE_KEY), patch.object(zai, "_OPENER", Broken()):
            with self.assertRaises(zai.ZaiError) as caught:
                zai.chat_ping()
        self.assertEqual(caught.exception.text, "API unreachable")

    def test_key_is_never_in_an_argv(self):
        self.assertEqual(zai.KEY_COMMAND, ("secret-tool", "lookup", "service", "z-ai", "key", "api"))


class QuotaTests(unittest.TestCase):
    def test_reads_five_hour_and_weekly_windows_with_raw_key_header(self):
        opener = _Opener(_quota(five_reset_ms=1_800_000_000_000, five_pct=1))
        with patch.object(zai, "read_key", return_value=FAKE_KEY), patch.object(zai, "_OPENER", opener):
            five, week = zai.read_quota()
        self.assertEqual(five, (1.0, 1_800_000_000.0))
        self.assertEqual(week, (3.0, 1_900_000_000.0))
        request, _ = opener.requests[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), FAKE_KEY)

    def test_ready_window_has_no_reset(self):
        opener = _Opener(_quota(five_reset_ms=None, five_pct=0))
        with patch.object(zai, "read_key", return_value=FAKE_KEY), patch.object(zai, "_OPENER", opener):
            five, _week = zai.read_quota()
        self.assertEqual(five, (0.0, None))


class ZaiKeepaliveTests(unittest.TestCase):
    def test_ping_ok_and_failures(self):
        self.assertTrue(ZaiKeepalive(ping_call=lambda: {}).ping().ok)

        def refused():
            raise zai.ZaiError("HTTP 401: key rejected or no plan")

        result = ZaiKeepalive(ping_call=refused).ping()
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "HTTP 401: key rejected or no plan")

        def broken():
            raise ValueError(FAKE_KEY)

        result = ZaiKeepalive(ping_call=broken).ping()
        self.assertEqual(result.error, "unexpected error")

    def test_activity_is_the_start_of_the_running_five_hour_window(self):
        reset = dt.datetime(2026, 11, 30, 15, 30, 12, tzinfo=UTC)
        provider = ZaiKeepalive(quota_call=lambda: ((0.0, reset.timestamp()), None))
        self.assertEqual(provider.detect_activity(), reset - dt.timedelta(hours=5))

    def test_no_window_or_unreadable_quota_means_unknown_activity(self):
        self.assertIsNone(ZaiKeepalive(quota_call=lambda: ((0.0, None), None)).detect_activity())
        self.assertIsNone(ZaiKeepalive(quota_call=lambda: (None, None)).detect_activity())

        def failing():
            raise zai.ZaiError("API unreachable")

        self.assertIsNone(ZaiKeepalive(quota_call=failing).detect_activity())

    def _decide(self, quota, now):
        provider = ZaiKeepalive(quota_call=lambda: quota)
        with tempfile.TemporaryDirectory() as tmp:
            agent = KeepaliveAgent(provider, Path(tmp) / "zai.json", clock=lambda: now)
            return agent.decide(now, provider.detect_activity())

    def test_skips_while_a_window_runs_and_pings_only_when_none_does(self):
        now = dt.datetime(2026, 11, 30, 12, 0, 10, tzinfo=UTC)
        running = ((40.0, (now + dt.timedelta(hours=1)).timestamp()), None)
        just_started = ((0.0, (now + dt.timedelta(hours=4, minutes=59)).timestamp()), None)
        expired = ((40.0, (now - dt.timedelta(seconds=1)).timestamp()), None)
        self.assertEqual(self._decide(running, now), ACTION_SKIP)
        self.assertEqual(self._decide(just_started, now), ACTION_SKIP)
        self.assertEqual(self._decide(expired, now), ACTION_PING)
        self.assertEqual(self._decide(((0.0, None), None), now), ACTION_PING)

    def test_claude_and_codex_keep_the_one_cycle_activity_window(self):
        from agentstatus.keepalive.core import ACTIVITY_WINDOW_SECONDS
        from agentstatus.keepalive.providers import ClaudeKeepalive
        with tempfile.TemporaryDirectory() as tmp:
            agent = KeepaliveAgent(ClaudeKeepalive(Path(tmp)), Path(tmp) / "claude.json")
            self.assertEqual(agent.activity_window, ACTIVITY_WINDOW_SECONDS)
            agent = KeepaliveAgent(ZaiKeepalive(), Path(tmp) / "zai.json")
            self.assertEqual(agent.activity_window, 5 * 3600)


class ZaiObservationTests(unittest.TestCase):
    def test_ok_snapshot(self):
        snapshot = observe.observe_zai(lambda: ((1.0, 1_800_000_000.0), (3.0, None)))
        self.assertEqual(snapshot.status, "ok")
        self.assertEqual(snapshot.five_hour, observe.Window(1.0, "2027-01-15T08:00:00Z"))
        self.assertEqual(snapshot.weekly, observe.Window(3.0, None))

    def test_failure_is_a_fixed_unavailable_detail(self):
        def failing():
            raise zai.ZaiError("HTTP 429: rate limited or quota used up")

        snapshot = observe.observe_zai(failing)
        self.assertEqual(snapshot.status, "unavailable")
        self.assertEqual(snapshot.detail, "zai quota: HTTP 429: rate limited or quota used up")

    def test_dispatch_without_a_key_degrades_safely(self):
        snapshot = observe.observe("zai")  # the module guard refuses the key
        self.assertEqual(snapshot.status, "unavailable")
        self.assertEqual(snapshot.detail, "zai quota: no Z.ai key in keyring")


class ZaiCliTests(unittest.TestCase):
    def test_zai_is_the_last_agent(self):
        self.assertEqual(keepalive_cli.AGENTS, ("claude", "codex", "zai"))
        self.assertEqual(doctor.check_providers_present()[1], True)

    def test_agent_status_zai_off_leaves_it_out(self):
        with patch.dict(os.environ, {"AGENT_STATUS_ZAI": "0"}):
            self.assertEqual(keepalive_cli.active_agents(), ("claude", "codex"))
        with patch.dict(os.environ, {"AGENT_STATUS_ZAI": ""}):
            self.assertEqual(keepalive_cli.active_agents(), ("claude", "codex", "zai"))

    def test_shared_model_and_prompt_options_do_not_reach_the_zai_ping(self):
        args = keepalive_cli.build_parser().parse_args(["--model", "x", "--prompt", "long prompt"])
        provider = keepalive_cli._build_provider("zai", args)
        self.assertIsInstance(provider, ZaiKeepalive)
        self.assertEqual((zai.PING_MODEL, zai.PING_PROMPT, zai.PING_MAX_TOKENS), ("glm-5.3-flash", "OK", 1))

    def test_once_without_a_key_records_a_failed_zai_ping(self):
        from agentstatus.keepalive import history
        from agentstatus.keepalive.providers import ClaudeKeepalive, CodexKeepalive, PingResult
        ok = lambda argv, **kw: PingResult(True, None)  # noqa: E731
        fixed = observe.Snapshot("unavailable", None, None, "fixture")
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            with patch.object(keepalive_cli, "ClaudeKeepalive",
                              side_effect=lambda *a, **kw: ClaudeKeepalive(*a, **{**kw, "runner": ok})), \
                 patch.object(keepalive_cli, "CodexKeepalive",
                              side_effect=lambda *a, **kw: CodexKeepalive(*a, **{**kw, "runner": ok})), \
                 patch.object(keepalive_cli.keepalive_observe, "observe", return_value=fixed), \
                 redirect_stdout(io.StringIO()) as out:
                self.assertEqual(keepalive_cli.main(["--once", "--state-dir", str(state_dir)]), 0)
            events = history.load_events(history.history_path(state_dir, "zai"))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["ping_status"], "fail")
        self.assertEqual(events[0]["ping_error"], "no Z.ai key in keyring")
        self.assertIn("ZAI", out.getvalue())


if __name__ == "__main__":
    unittest.main()
