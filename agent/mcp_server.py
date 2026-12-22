"""Allowlisted MCP tools and Docker execution for the local demo."""

import asyncio
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo_app"
_COMPOSE = ("docker", "compose", "--project-name", "opspilot-demo", "--file", str(DEMO / "compose.yaml"))
_STATE_COMPOSE = ("docker", "compose", "--project-name", "opspilot-state", "--file", str(ROOT / "state" / "compose.yaml"))
APPROVAL_ENV = "OPSPILOT_MCP_APPROVAL_KEY"
APPROVAL_FIELD = "opspilot/approval"


def compose(*args: str, input: Optional[bytes] = None, timeout: int = 12) -> subprocess.CompletedProcess:
    return subprocess.run([*_COMPOSE, *args], cwd=ROOT, capture_output=True, input=input, timeout=timeout)


def start_container(container_id: bytes) -> subprocess.CompletedProcess:
    if not re.fullmatch(rb"[0-9a-f]{64}", container_id):
        raise RuntimeError("Expected one demo container ID")
    return subprocess.run(
        ["docker", "container", "start", container_id.decode("ascii")],
        cwd=ROOT, capture_output=True, timeout=20,
    )


def prepare_state() -> subprocess.CompletedProcess:
    return subprocess.run(
        [*_STATE_COMPOSE, "up", "-d", "--wait", "--wait-timeout", "60"],
        cwd=ROOT, capture_output=True, timeout=90,
    )


def _signature(key: str, name: str, args: dict, nonce: str, expires: int) -> str:
    data = json.dumps([name, args, nonce, expires], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hmac.digest(key.encode(), data.encode(), "sha256").hex()


def approval_metadata(key: str, name: str, args: dict) -> dict:
    nonce, expires = secrets.token_hex(16), int(time.time()) + 600
    return {"nonce": nonce, "expires": expires, "signature": _signature(key, name, args, nonce, expires)}


def consume_approval(key: str, name: str, args: dict, approval, used: dict) -> bool:
    if not key or not isinstance(approval, dict):
        return False
    nonce, expires, signature = (approval.get(field) for field in ("nonce", "expires", "signature"))
    now = int(time.time())
    if (
        not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce)
        or type(expires) is not int or not now < expires <= now + 600
        or not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{64}", signature)
        or nonce in used
    ):
        return False
    if not hmac.compare_digest(signature, _signature(key, name, args, nonce, expires)):
        return False
    for old in [item for item, end in used.items() if end <= now]:
        del used[old]
    used[nonce] = expires
    return True


def make_server(key: str):
    from mcp.server import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool, ToolAnnotations

    from . import actions, policy, tools

    def action_spec(name, description, properties, tier):
        return Tool(
            name=name, description=description,
            input_schema={"type": "object", "properties": properties, "required": list(properties),
                          "additionalProperties": False},
            annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False),
            _meta={"opspilot/tier": tier},
        )

    catalog = [Tool(
        name=spec["name"], description=spec["description"], input_schema=spec["parameters"],
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False), _meta={"opspilot/tier": "read"},
    ) for spec in tools.TOOL_SPECS] + [
        action_spec("restart_service", "Start a stopped demo service or request an approved restart.",
                    {"service": {"type": "string", "enum": sorted(policy.SERVICES)}}, "low_risk"),
        action_spec("rollback_config", "Restore the last known good proxy configuration.", {}, "dangerous"),
        action_spec("terminate_db_sessions", "End up to five eligible idle API sessions.",
                    {"pids": {"type": "array", "items": {"type": "integer"}, "minItems": 1,
                              "maxItems": 5, "uniqueItems": True}}, "dangerous"),
    ]
    fixes = {name: getattr(actions, name) for name in policy.ACTION_TOOLS}
    used = {}

    async def list_tools(_context, _params):
        return ListToolsResult(tools=catalog)

    async def call_tool(_context, params):
        args = params.arguments if params.arguments is not None else {}
        name = params.name
        decision = policy.decide(name, args)
        if decision == policy.BLOCK:
            result = tools._result(error="Blocked by server policy")
        elif name in policy.READ_TOOLS:
            result = await asyncio.to_thread(tools.invoke_tool, name, args)
        else:
            if name == "restart_service":
                observed = await asyncio.to_thread(tools.service_status, args["service"])
                states = observed["data"].get("services", [])
                decision = policy.decide(name, args, states[0]["state"] if states else None)
            approval = (params.meta or {}).get(APPROVAL_FIELD)
            approved = consume_approval(key, name, args, approval, used)
            if approval is not None and not approved:
                result = tools._result(error="This action needs a fresh approval for its exact arguments")
            elif decision == policy.AUTO:
                result = await asyncio.to_thread(fixes[name], **args, start_only=True)
            elif approved:
                result = await asyncio.to_thread(fixes[name], **args)
            else:
                result = tools._result(error="This action needs a fresh approval for its exact arguments")
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(result))], structured_content=result,
            is_error=not result["ok"],
        )

    return Server("OpsPilot demo", on_list_tools=list_tools, on_call_tool=call_tool)


async def main() -> None:
    from mcp.server.stdio import stdio_server

    server = make_server(os.environ.get(APPROVAL_ENV, ""))
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    if sys.argv[1:] == ["--prepare-state"]:
        prepared = prepare_state()
        print((prepared.stderr or prepared.stdout).decode(errors="replace"), end="")
        raise SystemExit(prepared.returncode)
    if sys.argv[1:]:
        raise SystemExit("Unknown server option")
    asyncio.run(main())
