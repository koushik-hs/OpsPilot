"""Verify recovery through the demo's public health endpoint."""

import json
import os
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

from .tools import ToolResult, _NoRedirect, _result


HEALTH_TIMEOUT_SECONDS = 30
_MAX_HEALTH_BYTES = 4096


def _check_once(opener, url: str, timeout: float) -> ToolResult:
    try:
        try:
            response = opener.open(url, timeout=timeout)
        except HTTPError as exc:
            response = exc
        with response:
            status = response.status
            payload = response.read(_MAX_HEALTH_BYTES + 1)
    except (OSError, HTTPException):
        return _result(error="Could not reach the demo health endpoint", healthy=False, http_status=None)

    try:
        body = json.loads(payload) if len(payload) <= _MAX_HEALTH_BYTES else None
    except ValueError:
        body = None
    raw_checks = body.get("checks") if isinstance(body, dict) else None
    checks = {}
    if isinstance(raw_checks, dict):
        for dependency in ("postgres", "redis"):
            state = raw_checks.get(dependency)
            checks[dependency] = state if state in ("ok", "unavailable") else None
    healthy = (
        status == 200 and isinstance(body, dict) and body.get("status") == "ok"
        and checks == {"postgres": "ok", "redis": "ok"}
    )
    return _result(
        error=None if healthy else "The demo health endpoint did not confirm recovery",
        healthy=healthy, http_status=status, checks=checks,
    )


def health_check(*, retry: bool = True) -> ToolResult:
    """Probe public health once or retry for up to 30 seconds."""
    port = os.environ.get("OPSPILOT_PORT", "8080")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        return _result(error="Invalid local demo port", healthy=False, attempts=0)

    opener = build_opener(ProxyHandler({}), _NoRedirect())
    url = f"http://127.0.0.1:{port}/health"
    deadline = time.monotonic() + HEALTH_TIMEOUT_SECONDS
    attempts = 0
    last = _result(error="Demo health check timed out", healthy=False)
    while (remaining := deadline - time.monotonic()) > 0:
        attempts += 1
        last = _check_once(opener, url, timeout=min(5, remaining))
        if last["ok"] or not retry:
            break
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(1, remaining))
    last["data"]["attempts"] = attempts
    return last
