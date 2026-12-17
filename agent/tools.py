"""Bounded, read-only observations of the local demo stack."""

import inspect
import json
import os
import re
import subprocess
from http.client import HTTPException
from pathlib import Path
from typing import Literal, Mapping, Optional, TypedDict
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


DemoService = Literal["proxy", "api", "db", "cache"]


class ToolResult(TypedDict):
    ok: bool
    data: dict
    error: Optional[str]
    truncated: bool


class ToolSpec(TypedDict):
    name: str
    description: str
    parameters: dict


MAX_OUTPUT_BYTES = 16 * 1024
DEFAULT_LOG_LINES = 50
MAX_LOG_LINES = 100
INTERNAL_PORTS = {"proxy": 80, "api": 8000, "db": 5432, "cache": 6379}
_PROJECT = Path(__file__).resolve().parents[1]
_DEMO = _PROJECT / "demo_app"
_ACTIVE_CONFIG = _DEMO / "nginx" / "runtime" / "nginx.conf"
_COMPOSE = ("docker", "compose", "--project-name", "opspilot-demo", "--file", str(_DEMO / "compose.yaml"))
_READ_API_METRICS = (
    "import sys\n"
    "from urllib.request import ProxyHandler, build_opener\n"
    "with build_opener(ProxyHandler({})).open('http://127.0.0.1:8000/metrics', timeout=5) as response:\n"
    f"    sys.stdout.buffer.write(response.read({MAX_OUTPUT_BYTES + 1}))\n"
)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _result(*, error=None, truncated=False, **data) -> ToolResult:
    return {"ok": error is None, "data": data, "error": error, "truncated": truncated}


def _text_result(field, text, *, tail=False, error=None, truncated=False, **data) -> ToolResult:
    result = _result(error=error, truncated=truncated, **data)
    result["data"][field] = ""
    budget = MAX_OUTPUT_BYTES - len(json.dumps(result, ensure_ascii=True))
    if len(json.dumps(text, ensure_ascii=True)) - 2 > budget:
        result["truncated"] = True
        low, high = 0, min(len(text), budget)
        while low < high:
            size = (low + high + 1) // 2
            part = text[-size:] if tail else text[:size]
            if len(json.dumps(part, ensure_ascii=True)) - 2 <= budget:
                low = size
            else:
                high = size - 1
        text = (text[-low:] if tail else text[:low]) if low else ""
    result["data"][field] = text
    return result


def _supported(service: object) -> bool:
    return isinstance(service, str) and service in INTERNAL_PORTS


def _compose(*args: str, input: Optional[bytes] = None, timeout: int = 12) -> subprocess.CompletedProcess:
    return subprocess.run([*_COMPOSE, *args], cwd=_PROJECT, capture_output=True, input=input, timeout=timeout)


def service_status(service: Optional[DemoService] = None) -> ToolResult:
    """Return Compose state and the configured container port for demo services."""
    if service is not None and not _supported(service):
        return _result(error="Unknown demo service")
    selected = [service] if service is not None else list(INTERNAL_PORTS)
    try:
        response = _compose("ps", "--all", "--format", "json", *selected)
        if response.returncode:
            return _result(error="Could not read demo service state from Docker Compose")
        output = response.stdout.decode("utf-8").strip()
        # Compose versions have emitted both a JSON array and one object per line.
        rows = json.loads(output) if output.startswith("[") else [json.loads(line) for line in output.splitlines()]
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return _result(error="Could not read demo service state from Docker Compose")

    states = []
    for name in selected:
        row = next((row for row in rows if isinstance(row, dict) and row.get("Service") == name), {})
        state, health = row.get("State"), row.get("Health")
        if state not in ("created", "running", "paused", "restarting", "removing", "exited", "dead"):
            state = "unknown" if row else "missing"
        states.append({
            "service": name,
            "internal_port": INTERNAL_PORTS[name],
            "state": state,
            "health": health if health in ("starting", "healthy", "unhealthy") else None,
        })
    return _result(services=states)


def get_logs(service: DemoService, limit: int = DEFAULT_LOG_LINES) -> ToolResult:
    """Return a tail of this service's application logs from the last five minutes."""
    if not _supported(service):
        return _result(error="Unknown demo service")
    if type(limit) is not int or not 1 <= limit <= MAX_LOG_LINES:
        return _result(error=f"Log limit must be an integer from 1 to {MAX_LOG_LINES}")
    try:
        response = _compose(
            "logs", "--no-color", "--no-log-prefix", "--since", "5m", "--tail", str(limit + 1), service,
        )
    except (OSError, subprocess.TimeoutExpired):
        return _result(error="Could not read demo logs from Docker Compose")
    if response.returncode:
        return _result(error="Could not read demo logs from Docker Compose")
    lines = response.stdout.decode("utf-8", errors="replace").splitlines()
    return _text_result("logs", "\n".join(lines[-limit:]), tail=True, service=service, truncated=len(lines) > limit)


def get_metrics() -> ToolResult:
    """Read the public metrics response, including any proxy HTTP error."""
    port = os.environ.get("OPSPILOT_PORT", "8080")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        return _result(error="Invalid local demo port")
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        try:
            response = opener.open(f"http://127.0.0.1:{port}/metrics", timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            status = response.status
            body = response.read(MAX_OUTPUT_BYTES + 1)
    except (OSError, HTTPException):
        return _result(error="Could not reach the demo metrics endpoint")
    return _text_result(
        "body", body[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace"), http_status=status,
        error=None if status == 200 else f"Metrics endpoint returned HTTP {status}",
        truncated=len(body) > MAX_OUTPUT_BYTES,
    )


def read_config() -> ToolResult:
    """Read the active Nginx config from its fixed runtime file."""
    try:
        if not _ACTIVE_CONFIG.is_file() or _ACTIVE_CONFIG.resolve(strict=True) != _ACTIVE_CONFIG:
            return _result(error="Active proxy config is unavailable")
        with _ACTIVE_CONFIG.open("rb") as stream:
            contents = stream.read(MAX_OUTPUT_BYTES + 1)
    except (OSError, RuntimeError):
        return _result(error="Active proxy config is unavailable")
    return _text_result(
        "config", contents[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace"),
        truncated=len(contents) > MAX_OUTPUT_BYTES,
    )


def _metric_integer(body: bytes, name: bytes) -> Optional[int]:
    sample = re.search(rb"^" + name + rb" (-?[0-9]+)(?:\.0+)?$", body, re.MULTILINE)
    return int(sample[1]) if sample and len(sample[1]) <= 10 else None


def db_connections() -> ToolResult:
    """Read the API role's session count and limit through its monitoring connection."""
    unavailable = {"open": None, "limit": None}
    try:
        response = _compose("exec", "-T", "api", "python", "-c", _READ_API_METRICS)
    except (OSError, subprocess.TimeoutExpired):
        return _result(error="Could not reach the API's internal metrics endpoint", **unavailable)
    if response.returncode:
        return _result(error="Could not reach the API's internal metrics endpoint", **unavailable)
    count = _metric_integer(response.stdout, b"api_db_connections")
    limit = _metric_integer(response.stdout, b"api_db_connection_limit")
    if count is None or limit is None:
        return _result(error="PostgreSQL connection count and limit are unavailable", **unavailable)
    return _result(open=count, limit=limit)


def db_sessions() -> ToolResult:
    """List API-role session PIDs, states, and idle time in seconds."""
    try:
        response = _compose("exec", "-T", "api", "python", "/app/session_admin.py", "list")
        if response.returncode:
            return _result(error="PostgreSQL session information is unavailable")
        sessions = json.loads(response.stdout)
        if not isinstance(sessions, list):
            return _result(error="PostgreSQL returned an invalid session result")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return _result(error="PostgreSQL session information is unavailable")
    return _result(sessions=sessions[:100], truncated=len(sessions) > 100)


_TOOLS = {
    tool.__name__: tool for tool in (service_status, get_logs, get_metrics, read_config, db_connections, db_sessions)
}
_SERVICE_SCHEMA = {"type": "string", "enum": list(INTERNAL_PORTS)}
_PARAMETERS = {
    "service_status": {"service": _SERVICE_SCHEMA},
    "get_logs": {
        "service": _SERVICE_SCHEMA,
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LOG_LINES, "default": DEFAULT_LOG_LINES},
    },
}
TOOL_SPECS = tuple({
    "name": name,
    "description": tool.__doc__,
    "parameters": {
        "type": "object", "properties": _PARAMETERS.get(name, {}),
        "required": ["service"] if name == "get_logs" else [], "additionalProperties": False,
    },
} for name, tool in _TOOLS.items())


def invoke_tool(name: str, arguments: Mapping[str, object]) -> ToolResult:
    """Validate and dispatch the model's proposed read-only tool call."""
    tool = _TOOLS.get(name) if isinstance(name, str) else None
    if tool is None:
        return _result(error="Unknown tool")
    if not isinstance(arguments, Mapping):
        return _result(error="Tool arguments must be an object")
    try:
        bound = inspect.signature(tool).bind(**arguments)
    except TypeError:
        return _result(error="Invalid tool arguments")
    return tool(*bound.args, **bound.kwargs)
