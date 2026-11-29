import dataclasses
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _fixtures as fx
from agentstatus import poll as poll_mod
from agentstatus.adapters import codex, zai
from agentstatus.model import AgentStatus, Window

NOW = 1_000_000_000.0


def _zai_snapshot(now):
    return zai.Snapshot(Window(12.0, now + 3600, 300), Window(20.0, now + 86400, 10080),
                        None, "lite", None, None, None, now)


class DetectionAndOrderingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.env = fx.make_env(Path(self.tmp))
        self._orig = codex._app_server_snapshot
        codex._app_server_snapshot = lambda env: None
        self.addCleanup(setattr, codex, "_app_server_snapshot", self._orig)
        zai.reset_state()
        self.addCleanup(zai.reset_state)

    def _enable_zai(self):
        self.env = dataclasses.replace(self.env, zai_enabled=True)
        patcher_which = mock.patch.object(zai.shutil, "which", return_value="/usr/bin/secret-tool")
        patcher_fetch = mock.patch.object(zai, "fetch", side_effect=_zai_snapshot)
        patcher_which.start()
        patcher_fetch.start()
        self.addCleanup(patcher_which.stop)
        self.addCleanup(patcher_fetch.stop)

    def test_never_used_providers_are_hidden(self):
        # only claude has any local evidence; Z.ai is switched off
        fx.claude_activity(self.env, transcript_ts=NOW - 30)
        rows = poll_mod.collect(self.env, NOW)
        self.assertEqual([r.key for r in rows], ["claude"])

    def test_zai_disabled_makes_no_row_and_no_fetch(self):
        with mock.patch.object(zai, "fetch", side_effect=AssertionError("no fetch")):
            rows = poll_mod.collect(self.env, NOW)
        self.assertEqual(rows, [])

    def test_rows_sorted_by_recent_activity_newest_first(self):
        fx.codex_rollout(self.env, primary_pct=5, secondary_pct=5, now=NOW)
        fx.codex_history(self.env, ts=NOW - 10_000)
        # force codex rollout mtime old so codex activity < claude
        rp = next((self.env.codex_home / "sessions").rglob("rollout-*.jsonl"))
        os.utime(rp, (NOW - 10_000, NOW - 10_000))
        fx.claude_omarchy(self.env, fetched_at=NOW - 50, now=NOW)
        fx.claude_activity(self.env, transcript_ts=NOW - 5_000)
        rows = poll_mod.collect(self.env, NOW)
        self.assertEqual([r.key for r in rows], ["claude", "codex"])

    def test_zai_without_activity_evidence_sorts_last(self):
        self._enable_zai()
        fx.codex_rollout(self.env, primary_pct=5, secondary_pct=5, now=NOW)
        rp = next((self.env.codex_home / "sessions").rglob("rollout-*.jsonl"))
        os.utime(rp, (NOW - 10_000, NOW - 10_000))
        fx.claude_omarchy(self.env, fetched_at=NOW - 50, now=NOW)
        fx.claude_activity(self.env, transcript_ts=NOW - 5_000)
        rows = poll_mod.collect(self.env, NOW)
        self.assertEqual([r.key for r in rows], ["claude", "codex", "zai"])

    def test_ordering_is_not_by_token_or_percent(self):
        # claude (no capacity) most recent -> still first, ahead of a busy codex
        fx.codex_rollout(self.env, primary_pct=99, secondary_pct=99, now=NOW)
        rp = next((self.env.codex_home / "sessions").rglob("rollout-*.jsonl"))
        os.utime(rp, (NOW - 4000, NOW - 4000))
        fx.claude_activity(self.env, transcript_ts=NOW - 10)
        rows = poll_mod.collect(self.env, NOW)
        self.assertEqual(rows[0].key, "claude")

    def test_stale_provider_with_no_window_is_hidden(self):
        old = NOW - 40 * 24 * 3600
        fx.claude_activity(self.env, transcript_ts=old)
        rows = poll_mod.collect(self.env, NOW)
        self.assertEqual(rows, [])

    def test_stale_provider_that_still_has_a_window_is_kept(self):
        old = NOW - 40 * 24 * 3600
        fx.claude_omarchy(self.env, fetched_at=NOW - 60, now=NOW)
        fx.claude_activity(self.env, transcript_ts=old)
        rows = poll_mod.collect(self.env, NOW)
        self.assertEqual([r.key for r in rows], ["claude"])


class FailureIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.env = fx.make_env(Path(self.tmp))

    def test_one_adapter_raising_does_not_stop_the_others(self):
        fx.claude_omarchy(self.env, fetched_at=NOW - 60, now=NOW)
        fx.claude_activity(self.env, transcript_ts=NOW - 100)
        self.env = dataclasses.replace(self.env, zai_enabled=True)
        zai.reset_state()
        self.addCleanup(zai.reset_state)
        self.enterContext(mock.patch.object(zai.shutil, "which", return_value="/usr/bin/secret-tool"))
        self.enterContext(mock.patch.object(zai, "fetch", side_effect=_zai_snapshot))

        orig = codex.poll
        codex.poll = lambda env, now: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            # codex has evidence too, so it will be polled and will raise
            fx.codex_rollout(self.env, primary_pct=1, secondary_pct=1, now=NOW)
            rows = poll_mod.collect(self.env, NOW)
        finally:
            codex.poll = orig

        keys = {r.key for r in rows}
        self.assertIn("claude", keys)
        self.assertIn("zai", keys)
        codex_row = next(r for r in rows if r.key == "codex")
        self.assertEqual(codex_row.availability, "error")

    def test_failed_adapter_reuses_previous_good_row(self):
        fx.codex_rollout(self.env, primary_pct=1, secondary_pct=1, now=NOW)
        good = AgentStatus("codex", "CODEX", Window(20.0, NOW + 1000, 300), None,
                           "cache", 30.0, NOW - 100, "ok")
        orig = codex.poll
        codex.poll = lambda env, now: (_ for _ in ()).throw(RuntimeError("x"))
        try:
            rows = poll_mod.collect(self.env, NOW, {"codex": good})
        finally:
            codex.poll = orig
        codex_row = next(r for r in rows if r.key == "codex")
        self.assertEqual(codex_row.availability, "error")
        self.assertIsNotNone(codex_row.five_hour)   # kept from the previous good row


if __name__ == "__main__":
    unittest.main()
