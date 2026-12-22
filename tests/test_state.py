import io
import os
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from agent import loop
from agent.mcp_server import prepare_state
from agent.model import ToolCall
from agent.scripted_model import ScriptedAdapter, ScriptedTurn
from agent.state import StateStore
from agent.tools import _result
from tests import NoGeminiTestCase


class PowerLoss(BaseException):
    pass


@unittest.skipUnless(os.environ.get("OPSPILOT_STATE_TESTS") == "1", "Set OPSPILOT_STATE_TESTS=1 for state tests")
class StateIntegrationTests(NoGeminiTestCase):
    @classmethod
    def setUpClass(cls):
        prepared = prepare_state()
        if prepared.returncode:
            raise RuntimeError(prepared.stderr.decode(errors="replace"))
        cls.store = StateStore()

    def setUp(self):
        super().setUp()
        self.incident = self.store.create_incident("state-validation")

    def test_approval_is_exact_single_use_and_expires(self):
        tool, args = "terminate_db_sessions", {"pids": [41]}
        approval = self.store.create_approval(self.incident, tool, args, "approved")
        self.assertFalse(self.store.begin_tool(self.incident, "mismatch", tool, {"pids": [42]}, "ask", approval))
        self.assertIsNone(self.store.tool_call(self.incident, "mismatch"))
        self.assertTrue(self.store.begin_tool(self.incident, "valid", tool, args, "ask", approval))
        self.assertFalse(self.store.begin_tool(self.incident, "reused", tool, args, "ask", approval))
        expired = self.store.create_approval(self.incident, tool, args, "approved")
        with self.store.connection() as db:
            db.execute("UPDATE approvals SET expires_at = clock_timestamp() WHERE id = %s", (expired,))
        self.assertFalse(self.store.begin_tool(self.incident, "expired", tool, args, "ask", expired))

    def test_idempotency_key_never_reserves_twice(self):
        args = {"service": "db"}
        self.assertTrue(self.store.begin_tool(self.incident, "unique", "restart_service", args, "auto"))
        self.assertFalse(self.store.begin_tool(self.incident, "unique", "restart_service", args, "auto"))
        self.store.finish_tool(self.incident, "unique", _result())
        self.assertFalse(self.store.begin_tool(self.incident, "unique", "restart_service", args, "auto"))

    def test_operator_decision_is_scoped_atomic_and_rejects_expired_requests(self):
        args = {"pids": [41]}
        tool = "terminate_db_sessions"
        approval = self.store.create_approval(self.incident, tool, args, "pending")
        other = self.store.create_incident("other-state-validation")
        self.assertFalse(self.store.decide_pending(self.incident, approval, "approved"))
        self.store.set_status(self.incident, "awaiting_approval")
        self.assertFalse(self.store.decide_pending(other, approval, "approved"))
        self.assertEqual(self.store.pending_approvals(self.incident)[0]["arguments"], args)
        self.assertTrue(self.store.decide_pending(self.incident, approval, "approved"))
        self.assertFalse(self.store.decide_pending(self.incident, approval, "rejected"))
        self.assertEqual(self.store.approval_decision(self.incident, approval), "approved")
        self.assertTrue(self.store.begin_tool(self.incident, "operator", tool, args, "ask", approval))
        expired = self.store.create_approval(self.incident, tool, args, "pending")
        with self.store.connection() as db:
            db.execute("UPDATE approvals SET expires_at = clock_timestamp() WHERE id = %s", (expired,))
        self.assertFalse(self.store.decide_pending(self.incident, expired, "approved"))
        self.assertEqual(self.store.pending_approvals(self.incident), [])

    def run_with_power_loss(self, point):
        adapter = lambda: ScriptedAdapter([ScriptedTurn((ToolCall("restart", "restart_service", {"service": "db"}),))])
        healthy = False
        starts = 0
        client = Mock()
        client.list_specs.return_value = []

        def health(**_options):
            return _result(error=None if healthy else "stopped", healthy=healthy)

        def forward(name, _args, **_options):
            nonlocal healthy, starts
            if name == "service_status":
                return _result(services=[{"service": "db", "state": "exited" if not healthy else "running"}])
            if point == "before":
                raise PowerLoss
            starts += 1
            healthy = True
            if point == "during":
                raise PowerLoss
            return _result()

        client.call.side_effect = forward
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(output), \
                patch.object(loop, "connect_tools", side_effect=lambda: nullcontext(client)), \
                patch.object(loop.verify, "health_check", side_effect=health):
            options = {"store": self.store, "incident_id": self.incident, "trace_dir": Path(directory)}
            if point == "after":
                with patch.object(self.store, "finish_tool", side_effect=PowerLoss):
                    with self.assertRaises(PowerLoss):
                        loop.main(adapter(), **options)
            else:
                with self.assertRaises(PowerLoss):
                    loop.main(adapter(), **options)
            self.assertEqual(len(self.store.started(self.incident)), 1)
            self.assertEqual(loop.main(adapter(), **options), point != "before")

        calls = [entry for entry in client.call.call_args_list if entry.args[0] == "restart_service"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(starts, 0 if point == "before" else 1)
        self.assertEqual(self.store.started(self.incident), [])
        self.assertEqual(self.store.incident(self.incident)["status"], "escalated" if point == "before" else "resolved")

    def test_crash_before_action_does_not_retry_uncertain_work(self):
        self.run_with_power_loss("before")

    def test_crash_during_action_reconciles_without_repeating_it(self):
        self.run_with_power_loss("during")

    def test_crash_after_action_before_saving_reconciles_without_repeating_it(self):
        self.run_with_power_loss("after")

    def test_resume_uses_saved_turn_without_replaying_model_start(self):
        turns = [ScriptedTurn((ToolCall("read", "get_metrics", {}),)), ScriptedTurn(text="Escalate")]
        client = Mock()
        client.list_specs.return_value = []
        client.call.side_effect = [PowerLoss(), _result()]
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()), \
                patch.object(loop, "connect_tools", side_effect=lambda: nullcontext(client)), \
                patch.object(loop.verify, "health_check", return_value=_result(error="broken", healthy=False)):
            options = {"store": self.store, "incident_id": self.incident, "trace_dir": Path(directory)}
            with self.assertRaises(PowerLoss):
                loop.main(ScriptedAdapter(turns), **options)
            restored = ScriptedAdapter(turns)
            with patch.object(restored, "start", side_effect=AssertionError("Should use saved turn")):
                self.assertFalse(loop.main(restored, **options))
            self.assertEqual(client.call.call_count, 2)
        self.assertEqual(self.store.incident(self.incident)["status"], "escalated")
