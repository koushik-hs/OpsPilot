"""The controller's fixed stdio connection to the demo MCP server."""

import os
import secrets
import sys
from contextlib import contextmanager
from functools import partial

from .mcp_server import APPROVAL_ENV, APPROVAL_FIELD, ROOT, approval_metadata
from .tools import _result


class McpTools:
    def __init__(self, client, portal, key: str):
        self._client = client
        self._portal = portal
        self._key = key

    def list_specs(self):
        result = self._portal.call(self._client.list_tools)
        return [{"name": tool.name, "description": tool.description or "", "parameters": tool.input_schema}
                for tool in result.tools]

    def call(self, name: str, args: dict, *, approved: bool = False):
        meta = None
        if approved:
            meta = {APPROVAL_FIELD: approval_metadata(self._key, name, args)}
        try:
            response = self._portal.call(partial(self._client.call_tool, name, args, read_timeout_seconds=75, meta=meta))
        except Exception:
            return _result(error="The MCP server could not complete this call")
        result = response.structured_content
        if not isinstance(result, dict) or type(result.get("ok")) is not bool:
            return _result(error="The MCP server returned an invalid tool result")
        return result


@contextmanager
def connect_tools():
    from anyio.from_thread import start_blocking_portal
    from mcp import Client, StdioServerParameters

    key = secrets.token_hex(32)
    env = {APPROVAL_ENV: key}
    for name in ("OPSPILOT_PORT", "OPSPILOT_MAINTENANCE_PASSWORD"):
        value = os.environ.get(name)
        if value:
            env[name] = value
    params = StdioServerParameters(command=sys.executable, args=["-m", "agent.mcp_server"], cwd=ROOT, env=env)
    with start_blocking_portal() as portal:
        with portal.wrap_async_context_manager(Client(params)) as client:
            yield McpTools(client, portal, key)
