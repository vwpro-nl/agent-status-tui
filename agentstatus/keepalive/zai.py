"""Z.ai (GLM Coding Plan) for keepalive: one minimal model ping and one quota
read, implemented here directly (the dashboard's Z.ai adapter is not
imported -- this package stays self-contained).

Ping: ``POST /api/coding/paas/v4/chat/completions``, the plan's
OpenAI-compatible coding endpoint (calls there draw on the plan's quota; the
general ``/api/paas/v4`` endpoint would bill the account balance instead).
The request is as small as the API allows: the cheapest plan model
(``glm-5.3-flash``), a two-letter prompt, ``max_tokens`` 1 (the documented
minimum), the lowest ``reasoning_effort`` (thinking cannot be switched off
for this model), no system prompt, no tools, no streaming. Only the HTTP
outcome is judged; the reply text is never read.

Quota: ``GET /api/monitor/usage/quota/limit`` (the same monitoring call the
dashboard makes): the 5-hour and weekly credit windows, used by keepalive's
activity check and its post-slot observation.

Key handling is strict, as everywhere in this project: the API key is read
from the GNOME keyring (``secret-tool lookup service z-ai key api``, the key
on the subprocess's stdout, never in any argv) at the moment of a request,
placed only in the ``Authorization`` header, and dropped right after. It is
never logged, cached, written to disk, or put into any error text: errors
are fixed strings plus at most an HTTP status, a numeric API error code, or
a short sanitised server message. Redirects are never followed.
"""

from __future__ import annotations

import json
import re
import subprocess
import urllib.error
import urllib.request
from typing import Any

API_BASE = "https://api.z.ai"
CHAT_PATH = "/api/coding/paas/v4/chat/completions"
QUOTA_PATH = "/api/monitor/usage/quota/limit"
KEY_COMMAND = ("secret-tool", "lookup", "service", "z-ai", "key", "api")

PING_MODEL = "glm-5.3-flash"
PING_PROMPT = "OK"
PING_MAX_TOKENS = 1
PING_REASONING_EFFORT = "low"

KEY_TIMEOUT = 5.0
PING_TIMEOUT = 60.0
QUOTA_TIMEOUT = 5.0
MAX_BYTES = 1_000_000
FIVE_HOUR_SECONDS = 5 * 3600
WINDOW_TYPES = ("TOKENS_LIMIT", "CREDIT_LIMIT")


class ZaiError(Exception):
    """A fixed, key-free error text."""

    def __init__(self, text: str, *, status: int | None = None):
        super().__init__(text)
        self.text = text
        self.status = status


def read_key() -> str:
    try:
        completed = subprocess.run(list(KEY_COMMAND), stdin=subprocess.DEVNULL, capture_output=True,
                                   timeout=KEY_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        raise ZaiError("keyring lookup failed") from None
    key = completed.stdout.decode("utf-8", "replace").strip() if completed.returncode == 0 else ""
    if not key:
        raise ZaiError("no Z.ai key in keyring")
    return key


def _sanitise(text: Any, key: str) -> str:
    if not isinstance(text, str):
        return ""
    if key and key in text:
        return "(message withheld)"
    return re.sub(r"[^\x20-\x7e]", " ", text).strip()[:40]


def _error_code(payload: Any) -> str:
    """The numeric API error code (e.g. 1302, 1308), digits only, or ''."""
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else payload.get("code")
    code = str(code) if isinstance(code, (int, str)) and not isinstance(code, bool) else ""
    return code if code.isdigit() and len(code) <= 6 else ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the Authorization header must not travel on."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _request(method: str, path: str, authorization: str, body: dict | None, timeout: float) -> Any:
    """One bounded request; the parsed JSON body. Raises :class:`ZaiError`."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        API_BASE + path, data=data, method=method,
        headers={"Authorization": authorization, "Content-Type": "application/json",
                 "Accept": "application/json", "Accept-Language": "en-US,en"},
    )
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw = response.read(MAX_BYTES)
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            code = _error_code(json.loads(exc.read(MAX_BYTES).decode("utf-8", "replace")))
        except Exception:
            code = ""
        try:
            exc.close()
        except Exception:
            pass
        suffix = f" (code {code})" if code else ""
        if status in (401, 403):
            raise ZaiError(f"HTTP {status}: key rejected or no plan{suffix}", status=status) from None
        if status == 429:
            raise ZaiError(f"HTTP 429: rate limited or quota used up{suffix}", status=429) from None
        raise ZaiError(f"HTTP {status}{suffix}", status=status) from None
    except Exception:
        # URLError, timeouts, TLS, connection resets: never echo their text.
        raise ZaiError("API unreachable") from None
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, TypeError):
        raise ZaiError("malformed API response") from None
    if not isinstance(payload, dict):
        raise ZaiError("malformed API response")
    return payload


def chat_ping() -> dict:
    """The minimal model call. Returns the response body (only its shape is
    judged: a ``choices`` list); raises :class:`ZaiError` on any failure."""
    key = read_key()
    body = {
        "model": PING_MODEL,
        "messages": [{"role": "user", "content": PING_PROMPT}],
        "max_tokens": PING_MAX_TOKENS,
        "reasoning_effort": PING_REASONING_EFFORT,
        "stream": False,
    }
    try:
        payload = _request("POST", CHAT_PATH, f"Bearer {key}", body, PING_TIMEOUT)
        if not isinstance(payload.get("choices"), list) or not payload["choices"]:
            code = _error_code(payload)
            message = _sanitise((payload.get("error") or {}).get("message")
                                if isinstance(payload.get("error"), dict) else payload.get("msg"), key)
            label = f"API error {code}" if code else "API error"
            raise ZaiError(f"{label}: {message}" if message else label)
    finally:
        key = None  # drop the reference promptly
    return payload


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _window(item: dict | None) -> tuple[float | None, float | None] | None:
    """``(used_percent, resets_at_epoch_seconds)`` or None when neither is known."""
    if not isinstance(item, dict):
        return None
    used = _number(item.get("percentage"))
    if used is None:
        current, limit = _number(item.get("currentValue")), _number(item.get("usage"))
        used = current / limit * 100.0 if current is not None and limit else None
    used = max(0.0, min(100.0, used)) if used is not None else None
    reset = _number(item.get("nextResetTime"))
    reset = (reset / 1000.0 if reset > 10_000_000_000 else reset) if reset and reset > 0 else None
    if used is None and reset is None:
        return None
    return used, reset


def read_quota() -> tuple[tuple | None, tuple | None]:
    """``(five_hour, weekly)``, each ``(used_percent, resets_at)`` or None.
    Raises :class:`ZaiError`."""
    key = read_key()
    try:
        payload = _request("GET", QUOTA_PATH, key, None, QUOTA_TIMEOUT)  # raw key, no "Bearer"
    finally:
        key = None
    code = payload.get("code")
    if payload.get("success") is False or (isinstance(code, int) and code not in (0, 200)):
        raise ZaiError(f"quota API error {code}" if isinstance(code, int) else "quota API error")
    data = payload.get("data")
    limits = data.get("limits") if isinstance(data, dict) else None
    if not isinstance(limits, list):
        raise ZaiError("malformed quota response")
    items = [i for i in limits if isinstance(i, dict) and i.get("type") in WINDOW_TYPES]
    five = next((i for i in items if _number(i.get("number")) == 5), None)
    if five is None and len(items) == 1:
        five = items[0]
    week = next((i for i in items if i is not five), None)
    return _window(five), _window(week)
