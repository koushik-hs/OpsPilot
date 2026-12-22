import os
import unittest
from unittest.mock import patch

from agent.mcp_client import connect_tools
from agent.mcp_server import approval_metadata, consume_approval
from tests import NoGeminiTestCase, OfflineTestCase


class McpApprovalTests(OfflineTestCase):
    def test_approval_is_exact_expires_and_cannot_be_replayed(self):
        used = {}
        with patch("agent.mcp_server.time.time", return_value=1000):
            approval = approval_metadata("local-channel-key", "terminate_db_sessions", {"pids": [42]})
            self.assertFalse(consume_approval("local-channel-key", "terminate_db_sessions", {"pids": [43]}, approval, used))
            self.assertTrue(consume_approval("local-channel-key", "terminate_db_sessions", {"pids": [42]}, approval, used))
            self.assertFalse(consume_approval("local-channel-key", "terminate_db_sessions", {"pids": [42]}, approval, used))
        with patch("agent.mcp_server.time.time", return_value=1600):
            self.assertFalse(consume_approval("local-channel-key", "terminate_db_sessions", {"pids": [42]}, approval, {}))


@unittest.skipUnless(os.environ.get("OPSPILOT_MCP_TESTS") == "1", "Set OPSPILOT_MCP_TESTS=1 for stdio tests")
class McpStdioTests(NoGeminiTestCase):
    def test_lists_exact_tools_and_server_descriptions(self):
        with connect_tools() as client:
            catalog = {spec["name"]: spec for spec in client.list_specs()}
        self.assertEqual(set(catalog), {
            "service_status", "get_logs", "get_metrics", "read_config", "db_connections", "db_sessions",
            "restart_service", "rollback_config", "terminate_db_sessions",
        })
        self.assertIn("known good", catalog["rollback_config"]["description"])
        self.assertEqual(catalog["terminate_db_sessions"]["parameters"]["properties"]["pids"]["maxItems"], 5)

    def test_bad_arguments_and_unknown_names_are_safe_tool_errors(self):
        with connect_tools() as client:
            cases = (
                ("drop_database", {}), ("restart_service", {"service": "outside-demo"}),
                ("terminate_db_sessions", {"pids": [42, 42]}), ("get_logs", {"service": "db", "limit": 101}),
                ("rollback_config", {"approval": True}),
            )
            for name, args in cases:
                with self.subTest(name=name):
                    result = client.call(name, args)
                    self.assertFalse(result["ok"])
                    self.assertNotIn("could not complete", result["error"])

    def test_dangerous_actions_require_private_approval(self):
        with connect_tools() as client:
            self.assertIn("needs a fresh approval", client.call("rollback_config", {})["error"])
            outcome = client.call("terminate_db_sessions", {"pids": [42]})
            self.assertFalse(outcome["ok"])
            self.assertIn("needs a fresh approval", outcome["error"])
