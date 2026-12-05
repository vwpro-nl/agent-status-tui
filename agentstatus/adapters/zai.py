"""Z.ai (GLM Coding Plan) adapter.

Z.ai has no local session evidence, so every value comes from one read-only
monitoring endpoint that Z.ai's own coding-plan usage plugin uses. It is not
part of the documented public API and may change without notice:

* ``GET /api/monitor/usage/quota/limit`` -- the plan's quota windows. A
  window entry has type ``TOKENS_LIMIT`` (older responses) or
  ``CREDIT_LIMIT`` (seen live on the Lite plan, 2026-11): the one with
  ``number == 5`` (``unit`` 3, hours) is the 5-hour window, the other one
  (``unit`` 6, ``number`` 1: one week) is the weekly window. Other entries
  (``TIME_LIMIT`` / ``MCP_LIMIT``, the monthly MCP quota) are ignored. Often
  only ``percentage`` and ``nextResetTime`` are filled.

The row has the same shape as the other agents' rows (5h, reset, week,
reset, data); request/token totals (``/api/monitor/usage/model-usage``) are
not fetched, as no other agent has a comparable figure.

This is a monitoring call, not a model call; Z.ai does not state whether it
counts against the coding quota (it is not expected to).

Key handling is strict. The API key is read from the GNOME keyring through
``secret-tool lookup service z-ai key api`` at the moment of a request (the
key is on the subprocess's stdout, never in any argv), placed only in the
``Authorization`` header, and dropped right after. It is never logged,
cached, written to disk, or put into any status/detail/exception text: every
error surfaced here is a fixed string plus, at most, an HTTP status code or
a sanitised server message.

Polling is throttled independently of the dashboard's refresh: at most one
fetch per :data:`POLL_SECONDS`, a longer back-off after HTTP 429, and the
last good result is kept in memory and shown, marked stale, while the API
is failing.
"""

from __future__ import annotations

import dataclasses
import json
import re
import shutil
import subprocess
import urllib.error
import urllib.request

from ..env import Env
from ..model import FIVE_HOUR_MINUTES, WEEK_MINUTES, AgentStatus, Detection, Window

KEY = "zai"
DISPLAY_NAME = "Z.AI"

API_BASE = "https://api.z.ai"
QUOTA_PATH = "/api/monitor/usage/quota/limit"
KEY_COMMAND = ("secret-tool", "lookup", "service", "z-ai", "key", "api")

REQUEST_TIMEOUT = 5.0
KEY_TIMEOUT = 5.0
MAX_BYTES = 1_000_000
POLL_SECONDS = 300          # at most one fetch (one GET) per 5 minutes
BACKOFF_429_SECONDS = 600   # after HTTP 429
LIVE_SECONDS = 60           # a result younger than this is shown as LIVE
WINDOW_TYPES = ("TOKENS_LIMIT", "CREDIT_LIMIT")


NO_KEY = "no Z.ai key in keyring"


class ZaiError(Exception):
    """A fixed, key-free error text suitable for the dashboard row."""

    def __init__(self, text: str, *, status: int | None = None):
        super().__init__(text)
        self.text = text
        self.status = status


@dataclasses.dataclass(frozen=True)
class Snapshot:
    five_hour: Window | None
    weekly: Window | None
    level: str | None
    fetched_at: float


@dataclasses.dataclass
class _State:
    last_good: Snapshot | None = None
    last_error: str | None = None
    next_fetch_at: float = 0.0


_STATE = _State()


def reset_state() -> None:
    """Forget the cached result and back-off (tests, or a fresh process)."""
    global _STATE
    _STATE = _State()


# --- key + HTTP ---------------------------------------------------------------


def _read_key() -> str:
    """The API key from the keyring. Raises :class:`ZaiError` (key-free text)."""
    try:
        completed = subprocess.run(
            list(KEY_COMMAND), stdin=subprocess.DEVNULL, capture_output=True,
            timeout=KEY_TIMEOUT, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise ZaiError("keyring lookup failed") from None
    if completed.returncode != 0:
        raise ZaiError(NO_KEY)
    key = completed.stdout.decode("utf-8", "replace").strip()
    if not key:
        raise ZaiError(NO_KEY)
    return key


def _sanitise(text, key: str) -> str:
    """Short, single-line, printable server text that cannot carry the key."""
    if not isinstance(text, str):
        return ""
    if key and key in text:
        return "(message withheld)"
    return re.sub(r"[^\x20-\x7e]", " ", text).strip()[:40]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the Authorization header must not travel on."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _http_get_json(url: str, key: str):
    """One bounded GET. Raises :class:`ZaiError` with key-free text."""
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": key,  # raw key, no "Bearer" prefix
            "Accept-Language": "en-US,en",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with _OPENER.open(request, timeout=REQUEST_TIMEOUT) as response:
            raw = response.read(MAX_BYTES)
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            exc.close()
        except Exception:
            pass
        if status in (401, 403):
            raise ZaiError(f"HTTP {status}: key rejected or no plan", status=status) from None
        if status == 429:
            raise ZaiError("HTTP 429: rate limited", status=429) from None
        raise ZaiError(f"HTTP {status}", status=status) from None
    except Exception:
        # URLError, timeouts, TLS, connection resets: never echo their text.
        raise ZaiError("API unreachable") from None
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, TypeError):
        raise ZaiError("malformed API response") from None
    if not isinstance(payload, dict):
        raise ZaiError("malformed API response")
    code = payload.get("code")
    if payload.get("success") is False or (isinstance(code, int) and code not in (0, 200)):
        if code in (401, 1001):
            raise ZaiError(f"auth failed or no active plan ({code})")
        message = _sanitise(payload.get("msg"), key)
        label = f"API error {code}" if code is not None else "API error"
        raise ZaiError(f"{label}: {message}" if message else label)
    return payload.get("data")


# --- parsing --------------------------------------------------------------------


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _epoch(value) -> float | None:
    value = _number(value)
    if value is None or value <= 0:
        return None
    return value / 1000.0 if value > 10_000_000_000 else value


def _percent(item: dict) -> float | None:
    percent = _number(item.get("percentage"))
    if percent is None:
        used = _number(item.get("currentValue"))
        limit = _number(item.get("usage"))
        if used is not None and limit:
            percent = used / limit * 100.0
    if percent is None:
        return None
    return max(0.0, min(100.0, percent))


def _window(item: dict, nominal_minutes: int) -> Window | None:
    used = _percent(item)
    resets_at = _epoch(item.get("nextResetTime"))
    if used is None and resets_at is None:
        return None
    return Window(used_percent=used, resets_at=resets_at, nominal_minutes=nominal_minutes)


def parse_quota(data) -> tuple[Window | None, Window | None, str | None]:
    """``(five_hour, weekly, level)`` from a quota/limit ``data``."""
    if not isinstance(data, dict):
        raise ZaiError("malformed quota response")
    limits = data.get("limits")
    if not isinstance(limits, list):
        raise ZaiError("malformed quota response")
    token_items = [i for i in limits if isinstance(i, dict) and i.get("type") in WINDOW_TYPES]
    five_item = next((i for i in token_items if _number(i.get("number")) == 5), None)
    if five_item is None and len(token_items) == 1:
        # A single token window is the 5h one (the official plugin labels it so).
        five_item = token_items[0]
    week_item = next((i for i in token_items if i is not five_item), None)
    five_hour = _window(five_item, FIVE_HOUR_MINUTES) if five_item else None
    weekly = _window(week_item, WEEK_MINUTES) if week_item else None
    level = data.get("level") if isinstance(data.get("level"), str) else None
    return five_hour, weekly, level


def fetch(now: float) -> Snapshot:
    """Read the key, then one quota GET. Raises :class:`ZaiError` (key-free)."""
    key = _read_key()
    try:
        five_hour, weekly, level = parse_quota(_http_get_json(API_BASE + QUOTA_PATH, key))
    finally:
        key = None  # drop the reference promptly
    return Snapshot(five_hour, weekly, level, now)


# --- presentation ---------------------------------------------------------------


def _current_window(window: Window | None, now: float) -> Window | None:
    """A cached window whose reset has passed no longer describes the present."""
    if window is None or window.resets_at is None or window.resets_at > now:
        return window
    return None


# --- adapter interface ------------------------------------------------------------


def detect(env: Env) -> Detection:
    installed = env.zai_enabled and shutil.which(KEY_COMMAND[0]) is not None
    # No local activity evidence exists for Z.ai; the row sorts after agents
    # with a known last activity.
    return Detection(installed=installed, ever_used=installed, last_activity=None)


def poll(env: Env, now: float) -> AgentStatus:
    state = _STATE
    if now >= state.next_fetch_at:
        try:
            state.last_good = fetch(now)
            state.last_error = None
            state.next_fetch_at = now + POLL_SECONDS
        except ZaiError as exc:
            state.last_error = exc.text
            state.next_fetch_at = now + (BACKOFF_429_SECONDS if exc.status == 429 else POLL_SECONDS)
        except Exception:
            state.last_error = "unexpected error"
            state.next_fetch_at = now + POLL_SECONDS

    good = state.last_good
    if state.last_error is None and good is not None:
        age = max(0.0, now - good.fetched_at)
        return AgentStatus(
            key=KEY,
            display_name=DISPLAY_NAME,
            five_hour=_current_window(good.five_hour, now),
            weekly=_current_window(good.weekly, now),
            freshness_kind="live" if age < LIVE_SECONDS else "cache",
            source_age=age,
            last_activity=None,
            availability="ok",
        )

    # Like the other agents: an error is the data cell (orange age of the last
    # good values, or ERR); the fixed, key-free text is kept in ``detail``.
    error = state.last_error or "no data yet"
    if good is not None:
        return AgentStatus(
            key=KEY,
            display_name=DISPLAY_NAME,
            five_hour=_current_window(good.five_hour, now),
            weekly=_current_window(good.weekly, now),
            freshness_kind="cache",
            source_age=max(0.0, now - good.fetched_at),
            last_activity=None,
            availability="stale",
            detail=error,
        )
    return AgentStatus(
        key=KEY,
        display_name=DISPLAY_NAME,
        five_hour=None,
        weekly=None,
        freshness_kind="none",
        source_age=None,
        last_activity=None,
        # no key on this device (laptop2: the Z.ai key is only on laptop1) is not a failure
        availability="no-key" if error == NO_KEY else "error",
        detail=error,
    )
