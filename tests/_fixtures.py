"""Builders for throwaway fake home directories.  No real files, no credentials."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from agentstatus.env import Env

STRIP_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    return STRIP_ANSI.sub("", text)


def _write(path: Path, text: str, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if mtime is not None:
        import os

        os.utime(path, (mtime, mtime))
    return path


def iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )


def make_env(root: Path) -> Env:
    return Env(
        codex_home=root / "codex",
        claude_home=root / "claude",
        claude_json=root / "claude.json",
        claude_projects=root / "claude" / "projects",
        omarchy_claude_cache=root / "omarchy" / "claude-limits.json",
        zai_enabled=False,  # no keyring or network access in tests
    )


# --- codex ---------------------------------------------------------------


def codex_rollout(env: Env, *, primary_pct, secondary_pct, now, event_age=120,
                  five_hour_left=29 * 60, week_left=34 * 3600):
    rate = {
        "primary": {
            "used_percent": primary_pct,
            "resets_at": now + five_hour_left,
            "window_minutes": 300,
        },
        "secondary": {
            "used_percent": secondary_pct,
            "resets_at": now + week_left,
            "window_minutes": 10080,
        },
    }
    record = {
        "type": "event_msg",
        "timestamp": iso(now - event_age),
        "payload": {"type": "token_count", "rate_limits": rate},
    }
    _write(
        env.codex_home / "sessions" / "2026" / "09" / "05" / "rollout-abc.jsonl",
        json.dumps(record) + "\n",
        mtime=now - event_age,
    )


def codex_history(env: Env, *, ts):
    _write(
        env.codex_home / "history.jsonl",
        json.dumps({"session_id": "s", "ts": int(ts), "text": "do a thing"}) + "\n",
        mtime=ts,
    )


# --- claude -------------------------------------------------------------


def claude_omarchy(env: Env, *, fetched_at, five_pct=0.63, week_pct=0.62,
                   now=None, five_left=18 * 60, week_left=52 * 3600, five_reset=None):
    now = fetched_at if now is None else now
    if five_reset is None:
        five_reset = iso(now + five_left)
    payload = {
        "fetchedAtMs": int(fetched_at * 1000),
        "limits": [
            {"label": "Session (5-hour)", "percent": five_pct, "resetsAt": five_reset},
            {"label": "Weekly (7-day)", "percent": week_pct, "resetsAt": iso(now + week_left)},
        ],
    }
    _write(env.omarchy_claude_cache, json.dumps(payload))


def claude_json_cache(env: Env, *, fetched_at, five_pct=27, week_pct=49, now=None,
                      five_left=18 * 60, week_left=52 * 3600):
    now = fetched_at if now is None else now
    payload = {
        "cachedUsageUtilization": {
            "fetchedAtMs": int(fetched_at * 1000),
            "utilization": {
                "five_hour": {"utilization": five_pct, "resets_at": iso(now + five_left)},
                "seven_day": {"utilization": week_pct, "resets_at": iso(now + week_left)},
            },
        }
    }
    _write(env.claude_json, json.dumps(payload))


def claude_activity(env: Env, *, transcript_ts=None, history_ts=None):
    if transcript_ts is not None:
        p = _write(
            env.claude_projects / "-home-x" / "session.jsonl",
            json.dumps({"type": "assistant", "timestamp": iso(transcript_ts)}) + "\n",
        )
        import os

        os.utime(p, (transcript_ts, transcript_ts))
    if history_ts is not None:
        _write(
            env.claude_home / "history.jsonl",
            json.dumps({"display": "hi", "timestamp": int(history_ts * 1000),
                        "project": "/x"}) + "\n",
        )


def block_real_zai_key():
    """A patcher no keepalive test runs without: the real Z.ai key (and so the
    real API) can never be reached; a provider left unpatched just fails."""
    from unittest.mock import patch
    from agentstatus.keepalive import zai

    def refuse():
        raise zai.ZaiError("no Z.ai key in keyring")

    return patch.object(zai, "read_key", refuse)
