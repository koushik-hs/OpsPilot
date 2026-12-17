"""Standalone recovery operations for the local demo stack."""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from threading import Lock
from typing import Optional, Sequence

from .tools import DemoService, ToolResult, _ACTIVE_CONFIG, _DEMO, _compose, _result, _supported


_GOOD_CONFIG = _DEMO / "nginx" / "nginx.good.conf"
_CONTAINER_GOOD = "/etc/nginx/nginx.good.conf"
_CONTAINER_RUNTIME = "/etc/nginx/runtime/nginx.conf"
_ROLLBACK_LOCK = Lock()
_IO_FAILURE = (OSError, RuntimeError, subprocess.TimeoutExpired)


def restart_service(
    service: Optional[DemoService] = None, *extra: object, start_only: bool = False, **unknown: object,
) -> ToolResult:
    """Restart exactly one existing demo service."""
    if extra or unknown or not _supported(service) or type(start_only) is not bool:
        return _result(error="Expected one demo service: proxy, api, db, or cache")
    try:
        if start_only:
            # A concurrent start must not turn an automatic recovery into a restart.
            listing = _compose("ps", "--all", "--quiet", "--no-trunc", service)
            container = listing.stdout.strip()
            if listing.returncode or not re.fullmatch(rb"[0-9a-f]{64}", container):
                return _result(error="Could not identify one demo service container", service=service)
            outcome = subprocess.run(
                ["docker", "container", "start", container.decode("ascii")],
                cwd=_DEMO.parent, capture_output=True, timeout=20,
            )
        else:
            outcome = _compose("restart", "--no-deps", "--timeout", "5", service, timeout=20)
    except _IO_FAILURE:
        return _result(error="Docker Compose could not restart the service", service=service)
    return _result(
        error=None if outcome.returncode == 0 else "Docker Compose could not restart the service", service=service,
    )


def _nginx(*args: str) -> bool:
    return _compose("exec", "-T", "proxy", "nginx", *args).returncode == 0


def _replace_runtime(contents: bytes) -> None:
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=_ACTIVE_CONFIG.parent, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(contents)
        pending.replace(_ACTIVE_CONFIG)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def rollback_config(*extra: object, **unknown: object) -> ToolResult:
    """Validate and restore the fixed known-good Nginx config, then reload it."""
    if extra or unknown:
        return _result(error="Config rollback takes no arguments")
    with _ROLLBACK_LOCK:
        try:
            if not _GOOD_CONFIG.is_file() or _GOOD_CONFIG.resolve(strict=True) != _GOOD_CONFIG:
                return _result(error="The known-good Nginx config is unavailable")
            if _ACTIVE_CONFIG.resolve() != _ACTIVE_CONFIG or _ACTIVE_CONFIG.is_symlink():
                return _result(error="The runtime Nginx config path is unsafe")
            if _ACTIVE_CONFIG.exists() and not _ACTIVE_CONFIG.is_file():
                return _result(error="The runtime Nginx config path must be a file")
            good = _GOOD_CONFIG.read_bytes()
            previous = _ACTIVE_CONFIG.read_bytes() if _ACTIVE_CONFIG.exists() else None
            if not _nginx("-t", "-c", _CONTAINER_GOOD):
                return _result(error="Nginx could not validate the known-good config")
            _replace_runtime(good)
        except _IO_FAILURE:
            return _result(error="Could not prepare the Nginx config rollback")

        try:
            if _nginx("-t", "-c", _CONTAINER_RUNTIME) and _nginx("-s", "reload", "-c", _CONTAINER_RUNTIME):
                return _result(service="proxy", reloaded=True)
        except _IO_FAILURE:
            pass

        try:
            if previous is None:
                _ACTIVE_CONFIG.unlink(missing_ok=True)
            else:
                _replace_runtime(previous)
        except _IO_FAILURE:
            return _result(error="Nginx reload failed and the previous runtime file could not be restored")

        previous_reloaded = False
        if previous is not None:
            try:
                previous_reloaded = _nginx("-t", "-c", _CONTAINER_RUNTIME) and _nginx(
                    "-s", "reload", "-c", _CONTAINER_RUNTIME,
                )
            except _IO_FAILURE:
                pass
        return _result(error="Nginx reload failed", runtime_restored=True, previous_reloaded=previous_reloaded)


def terminate_db_sessions(
    pids: Optional[Sequence[int]] = None, *extra: object, **unknown: object,
) -> ToolResult:
    """Request termination of up to five explicit, eligible API-role PIDs."""
    if (
        extra or unknown or not isinstance(pids, (list, tuple)) or not 1 <= len(pids) <= 5
        or any(type(pid) is not int or not 1 <= pid <= 2_147_483_647 for pid in pids)
        or len(set(pids)) != len(pids)
    ):
        return _result(error="Expected one to five distinct positive PostgreSQL PIDs")

    password = os.environ.get("OPSPILOT_MAINTENANCE_PASSWORD") or "catalog_maintenance_local"
    request = json.dumps({"pids": pids, "password": password}).encode()
    try:
        response = _compose("exec", "-T", "api", "python", "/app/session_admin.py", "terminate", input=request)
        if response.returncode:
            return _result(error="PostgreSQL could not complete the termination request")
        outcomes = json.loads(response.stdout)
    except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError):
        return _result(error="PostgreSQL could not complete the termination request")

    if (
        not isinstance(outcomes, list) or len(outcomes) != len(pids)
        or any(not isinstance(row, dict) or row.get("pid") != pid
               or row.get("status") not in ("terminated", "ineligible", "not_terminated")
               for row, pid in zip(outcomes, pids))
    ):
        return _result(error="PostgreSQL returned an invalid termination result")
    complete = all(row["status"] == "terminated" for row in outcomes)
    return _result(error=None if complete else "One or more requested PIDs were not terminated", sessions=outcomes)
