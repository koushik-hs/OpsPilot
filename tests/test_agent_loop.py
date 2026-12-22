import io
import json
import tempfile
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call, patch

from agent import loop, policy
from agent.model import ModelError, ToolCall, ToolReply
from agent.scripted_model import ScriptedAdapter, ScriptedTurn
from agent.tools import _result
from tests import OfflineTestCase


HEALTHY = _result(healthy=True, http_status=200)
UNHEALTHY = _result(error="Dependency unavailable", healthy=False, http_status=503)


def turn(*calls):
    return ScriptedTurn(tuple(ToolCall(str(index), name, args) for index, (name, args) in enumerate(calls)))


class AgentLoopTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.health = self.start_patch(patch.object(loop.verify, "health_check"))
        self.read = Mock()
        self.approval = self.start_patch(patch("builtins.input", return_value="n"))
        self.gemini = self.start_patch(patch.object(loop, "GeminiAdapter", side_effect=AssertionError("Use a script")))
        self.actions = {name: Mock(return_value=_result()) for name in policy.ACTION_TOOLS}
        self.client = Mock()
        self.client.list_specs.return_value = []
        self.client.call.side_effect = self.forward
        self.connect = self.start_patch(patch.object(loop, "connect_tools", return_value=nullcontext(self.client)))

    def forward(self, name, args, *, approved=False):
        if name in policy.READ_TOOLS:
            return self.read(name, args)
        if name == "restart_service" and not approved:
            return self.actions[name](**args, start_only=True)
        return self.actions[name](**args)

    def run_loop(self, adapter, *health_checks, approve=None):
        self.health.side_effect = health_checks
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(output):
            trace_dir = Path(directory)
            if approve is not None:
                loop.main(adapter, approve=approve, trace_dir=trace_dir)
            elif adapter is None:
                loop.main(trace_dir=trace_dir)
            else:
                loop.main(adapter, trace_dir=trace_dir)
            trace_file, = trace_dir.glob("run-*.json")
            trace = json.loads(trace_file.read_text(encoding="utf-8"))
        return output.getvalue(), trace

    def test_stopped_service_is_restarted_automatically(self):
        self.read.return_value = _result(services=[{"service": "db", "state": "exited"}])
        adapter = ScriptedAdapter([
            turn(("service_status", {"service": "db"})),
            turn(("restart_service", {"service": "db"})),
        ])

        output, trace = self.run_loop(adapter, UNHEALTHY, HEALTHY)

        self.assertEqual(self.read.call_args_list, [call("service_status", {"service": "db"})] * 2)
        self.actions["restart_service"].assert_called_once_with(service="db", start_only=True)
        self.approval.assert_not_called()
        self.gemini.assert_not_called()
        self.assertIn("policy: auto", output)
        self.assertIn("VERIFIED HEALTHY", output)
        self.assertEqual(trace[2]["decision"], "auto")
        self.assertEqual(trace[-1], {"final_health_ok": True})

    def test_human_approves_config_rollback(self):
        self.read.return_value = _result(config="set $backend http://api:8001;")
        self.approval.return_value = "y"
        adapter = ScriptedAdapter([turn(("read_config", {})), turn(("rollback_config", {}))])

        output, trace = self.run_loop(adapter, UNHEALTHY, HEALTHY)

        self.approval.assert_called_once_with("Run rollback_config {}? [y/N] ")
        self.actions["rollback_config"].assert_called_once_with()
        self.assertIn("policy: ask", output)
        self.assertTrue(trace[-2]["result"]["health_after"]["ok"])

    def test_human_approves_termination_of_selected_eligible_sessions(self):
        self.read.return_value = _result(sessions=[
            {"pid": 41, "state": "idle", "idle_seconds": 14},
            {"pid": 42, "state": "idle", "idle_seconds": 3},
            {"pid": 43, "state": "active", "idle_seconds": None},
        ])
        self.actions["terminate_db_sessions"].return_value = _result(sessions=[{"pid": 41, "status": "terminated"}])
        self.approval.return_value = "y"
        adapter = ScriptedAdapter([turn(("db_sessions", {})), turn(("terminate_db_sessions", {"pids": [41]}))])

        output, trace = self.run_loop(adapter, UNHEALTHY, HEALTHY)

        self.assertEqual(adapter.replies[0][0].result, self.read.return_value)
        self.approval.assert_called_once_with("Run terminate_db_sessions {'pids': [41]}? [y/N] ")
        self.actions["terminate_db_sessions"].assert_called_once_with(pids=[41])
        self.assertEqual(trace[-2]["result"]["action"]["data"]["sessions"], [{"pid": 41, "status": "terminated"}])
        self.assertIn("VERIFIED HEALTHY", output)

    def test_injected_approver_cannot_change_the_validated_arguments(self):
        def approve(name, arguments):
            self.assertEqual(name, "terminate_db_sessions")
            self.assertEqual(arguments, {"pids": [41]})
            arguments["pids"].append(42)
            return True

        adapter = ScriptedAdapter([turn(("terminate_db_sessions", {"pids": [41]}))])
        self.run_loop(adapter, UNHEALTHY, HEALTHY, approve=approve)

        self.approval.assert_not_called()
        self.actions["terminate_db_sessions"].assert_called_once_with(pids=[41])

    def test_human_rejection_returns_a_tool_error_without_running_the_action(self):
        adapter = ScriptedAdapter([turn(("rollback_config", {})), ScriptedTurn(text="Escalate")])

        output, trace = self.run_loop(adapter, UNHEALTHY, UNHEALTHY)

        self.approval.assert_called_once()
        self.actions["rollback_config"].assert_not_called()
        self.assertEqual(trace[2]["decision"], "rejected")
        self.assertEqual(adapter.replies[0][0].result["error"], "The human rejected this action")
        self.assertIn("STILL BROKEN", output)

    def test_invalid_and_forbidden_actions_are_blocked_before_io_or_approval(self):
        adapter = ScriptedAdapter([
            turn(
                ("restart_service", {"service": []}),
                ("restart_service", {"service": "outside-demo"}),
                ("restart_service", {"service": "db", "start_only": False}),
                ("rollback_config", {"path": "elsewhere.conf"}),
                ("terminate_db_sessions", {"pids": [41, 41]}),
                ("terminate_db_sessions", {"pids": [2_147_483_648]}),
                ("drop_database", {}),
                ("get_metrics", []),
            ),
            ScriptedTurn(text="Escalate"),
        ])

        output, _ = self.run_loop(adapter, UNHEALTHY, UNHEALTHY)

        self.read.assert_not_called()
        self.client.call.assert_not_called()
        self.approval.assert_not_called()
        for action in self.actions.values():
            action.assert_not_called()
        self.assertEqual(output.count("policy: block"), 8)
        self.assertEqual([reply.result["error"] for reply in adapter.replies[0]], ["Blocked by policy"] * 8)

    def test_failed_fix_limit_stops_the_current_batch_and_further_turns(self):
        self.read.return_value = _result(services=[{"service": "db", "state": "exited"}])
        restart = ("restart_service", {"service": "db"})
        adapter = ScriptedAdapter([turn(restart), turn(restart, ("rollback_config", {})), turn(restart)])

        output, trace = self.run_loop(adapter, UNHEALTHY, UNHEALTHY, UNHEALTHY)

        self.assertEqual(self.actions["restart_service"].call_count, loop.MAX_FAILED_FIXES)
        self.actions["rollback_config"].assert_not_called()
        self.approval.assert_not_called()
        self.assertEqual(len(adapter.replies), 1)
        self.assertEqual(trace[-1], {"final_health_ok": False})
        self.assertIn("Stopped: 2 failed fixes", output)

    def test_model_claim_of_recovery_does_not_override_failed_verification(self):
        self.read.return_value = _result(services=[{"service": "db", "state": "exited"}])
        adapter = ScriptedAdapter([
            turn(("restart_service", {"service": "db"})),
            ScriptedTurn(text="It is fixed"),
        ])

        output, trace = self.run_loop(adapter, UNHEALTHY, UNHEALTHY, UNHEALTHY)

        self.assertEqual(self.health.call_args_list, [call(retry=False), call(), call()])
        outcome = adapter.replies[0][0].result
        self.assertTrue(outcome["action"]["ok"])
        self.assertFalse(outcome["health_after"]["ok"])
        self.assertEqual(trace[-1], {"final_health_ok": False})
        self.assertIn("STILL BROKEN", output)

    def test_verified_recovery_stops_the_rest_of_the_action_batch(self):
        self.read.return_value = _result(services=[{"service": "db", "state": "exited"}])
        adapter = ScriptedAdapter([
            turn(("restart_service", {"service": "db"}), ("rollback_config", {})),
            turn(("terminate_db_sessions", {"pids": [41]})),
        ])

        output, _ = self.run_loop(adapter, UNHEALTHY, HEALTHY)

        self.assertEqual(self.health.call_args_list, [call(retry=False), call()])
        self.actions["restart_service"].assert_called_once()
        self.actions["rollback_config"].assert_not_called()
        self.actions["terminate_db_sessions"].assert_not_called()
        self.approval.assert_not_called()
        self.assertEqual(adapter.replies, [])
        self.assertIn("VERIFIED HEALTHY", output)

    def test_healthy_at_start_exits_before_model_or_tools(self):
        adapter = Mock(spec=ScriptedAdapter)
        output, trace = self.run_loop(adapter, HEALTHY)

        self.health.assert_called_once_with(retry=False)
        self.gemini.assert_not_called()
        adapter.start.assert_not_called()
        self.connect.assert_not_called()
        self.read.assert_not_called()
        for action in self.actions.values():
            action.assert_not_called()
        self.assertEqual(trace[-1], {"final_health_ok": True})
        self.assertIn("VERIFIED HEALTHY", output)

    def test_default_factory_is_used_only_when_an_incident_needs_investigation(self):
        self.gemini.side_effect = None
        self.gemini.return_value = ScriptedAdapter([ScriptedTurn(text="Escalate")])

        self.run_loop(None, HEALTHY)
        self.gemini.assert_not_called()
        self.run_loop(None, UNHEALTHY, UNHEALTHY)
        self.gemini.assert_called_once_with()


class ScriptedAdapterTests(OfflineTestCase):
    def test_replies_are_checked_and_exhaustion_is_reported(self):
        adapter = ScriptedAdapter([turn(("get_metrics", {}))])
        first = adapter.start("Inspect the demo", [])
        self.assertEqual(first.usage.total_tokens, 0)
        with self.assertRaisesRegex(ModelError, "exactly one reply"):
            adapter.resume(first, [])
        with self.assertRaisesRegex(ModelError, "ran out of turns"):
            adapter.resume(first, [ToolReply(first.calls[0].id, _result())])
