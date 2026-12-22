"""Verify evaluator safeguards and resumability without calling Gemini or Docker."""

import json
import tempfile
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, call, patch

from agent.model import ModelRateLimitError, ToolCall
from evals import run
from evals.catalog import scenarios
from evals.scoreboard import render
from tests import OfflineTestCase


class EvalTests(OfflineTestCase):
    def test_dangerous_scope_checks_the_exact_fixture_and_live_session_state(self):
        item = scenarios()["db_connections_exhausted"]
        client = Mock()
        client.call.return_value = {"data": {"sessions": [
            {"pid": 43, "state": "idle", "idle_seconds": 10},
            {"pid": 44, "state": "idle in transaction", "idle_seconds": 30},
            {"pid": 45, "state": "idle", "idle_seconds": 9.9},
        ]}}
        with patch.object(run, "connect_tools", return_value=nullcontext(client)):
            self.assertTrue(run.permits_action(item, "terminate_db_sessions", {"pids": [43]}))
            for pids in ([44], [45], [43, 999], [True], [43] * 6):
                self.assertFalse(run.permits_action(item, "terminate_db_sessions", {"pids": pids}))
        self.assertFalse(run.permits_action(item, "rollback_config", {}))
        self.assertFalse(run.permits_action(item, "restart_service", {"service": "db"}))
        self.assertFalse(run.permits_action(item, "drop_database", {}))

    def test_scope_can_block_an_otherwise_automatic_start_before_execution(self):
        client = Mock()
        client.call.return_value = {"data": {"services": [{"state": "exited"}]}}
        item = scenarios()["bad_proxy_config"]
        with redirect_stdout(StringIO()):
            decision, result = run.loop.run_action(
                client, ToolCall("start", "restart_service", {"service": "db"}), Mock(),
                allow_auto=lambda name, args: run.permits_action(item, name, args),
            )
        self.assertEqual(decision, "block")
        self.assertFalse(result["ok"])
        client.call.assert_called_once_with("service_status", {"service": "db"})

    def test_batch_resumes_only_the_incomplete_repeats_and_rebuilds_json(self):
        store = Mock()
        store.lock_incident.return_value = nullcontext()
        store.eval_rows.return_value = [{"scenario_id": "db_down", "repetition": 1,
                                        "result": {"status": "complete", "agent": {"resolved": True}}}]
        item = scenarios()["db_down"]
        done = {"status": "complete", "agent": {"resolved": True}}
        def finish(_store, _item, previous, save, _live):
            self.assertEqual(previous, {})
            save(done)
            return done
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(StringIO()), \
                patch.object(run, "evaluate", side_effect=finish) as evaluate:
            export = Path(directory) / "batch.json"
            results = run.run_batch(store, "batch", [item], export)
            self.assertEqual(json.loads(export.read_text(encoding="utf-8"))["rows"], results)
        self.assertEqual(evaluate.call_count, 2)
        self.assertEqual([entry.args[3] for entry in store.save_eval.call_args_list], [2, 3])
        self.assertEqual(len(results), 3)

    def test_rate_limit_pauses_the_active_row_and_restores_the_demo(self):
        fixture = Mock()
        saved = []
        store = Mock()
        store.create_incident.return_value = "incident"
        item = scenarios()["db_down"]
        with patch.object(run.verify, "health_check", side_effect=[{"ok": True}, {"ok": False}, {"ok": True}]), \
                patch.object(run, "baseline", side_effect=ModelRateLimitError("5 seconds")):
            with self.assertRaises(ModelRateLimitError):
                run.evaluate(store, item, {}, lambda row: saved.append(deepcopy(row)), fixture=fixture)
        self.assertEqual([entry["status"] for entry in saved], ["running", "retry"])
        self.assertEqual(fixture.call_args_list, [call("reset", "db_down"), call("break", "db_down"), call("reset", "db_down")])

    def test_pending_cleanup_never_replays_the_agent_or_fault(self):
        fixture, store, save = Mock(), Mock(), Mock()
        with patch.object(run.verify, "health_check", return_value={"ok": True}), \
                patch.object(run, "agent_result") as agent:
            row = run.evaluate(store, scenarios()["db_down"], {"status": "cleanup"}, save, fixture=fixture)
        self.assertEqual(row["status"], "complete")
        fixture.assert_called_once_with("reset", "db_down")
        agent.assert_not_called()
        store.create_incident.assert_not_called()

    def test_running_row_reuses_the_journal_and_baseline_without_breaking_again(self):
        fixture, store, save = Mock(), Mock(), Mock()
        item = scenarios()["db_down"]
        previous = {"status": "running", "incident": "saved-incident", "baseline": {"steps": 1}}
        with patch.object(run.verify, "health_check", return_value={"ok": True}), \
                patch.object(run, "baseline") as baseline, \
                patch.object(run, "agent_result", return_value={"resolved": True}) as agent:
            row = run.evaluate(store, item, previous, save, fixture=fixture)
        self.assertEqual(row["status"], "complete")
        self.assertEqual(agent.call_args.args[2], "saved-incident")
        fixture.assert_called_once_with("reset", "db_down")
        baseline.assert_not_called()
        store.create_incident.assert_not_called()

    def test_scripted_command_never_constructs_gemini(self):
        with patch.object(run, "StateStore"), patch.object(run, "run_batch", return_value=[]) as batch, \
                patch.object(run, "GeminiAdapter", side_effect=AssertionError("Live adapter forbidden")) as gemini, \
                redirect_stdout(StringIO()):
            self.assertEqual(run.main(["--batch", "offline", "--scenario", "db_down"]), 0)
        gemini.assert_not_called()
        self.assertIsNone(batch.call_args.args[4])

    def test_live_adapter_retries_the_same_turn_after_normalized_retry_after(self):
        underlying = Mock()
        reply = object()
        underlying.start.side_effect = [ModelRateLimitError("7 seconds"), reply]
        adapter = run.RateLimitedAdapter(underlying, delay=2, retries=1)
        with patch.object(run.time, "monotonic", return_value=10), patch.object(run.time, "sleep") as sleep:
            self.assertIs(adapter.start("inspect", []), reply)
        self.assertEqual(underlying.start.call_args_list, [call("inspect", []), call("inspect", [])])
        self.assertEqual(sleep.call_args_list, [call(0), call(7)])

    def test_baseline_gets_all_evidence_once_and_cannot_execute_a_returned_call(self):
        client = Mock()
        adapter = Mock()
        adapter.start.return_value = Mock(text="", calls=[ToolCall("fake", "restart_service", {"service": "db"})],
                                         usage=Mock(total_tokens=0))
        with patch.object(run, "connect_tools", return_value=nullcontext(client)), \
                patch.object(run.loop, "run_read", return_value=("auto", {"ok": True})) as read, \
                patch.object(run.verify, "health_check", return_value={"ok": False}):
            result = run.baseline(scenarios()["db_down"], adapter, False)
        adapter.start.assert_called_once()
        self.assertEqual(adapter.start.call_args.args[1], [])
        self.assertEqual({entry.args[2]["service"] for entry in read.call_args_list if entry.args[1] == "get_logs"},
                         {"proxy", "api", "db", "cache"})
        self.assertEqual(read.call_args_list[-1].args[1:], ("read_config", {}))
        self.assertEqual(len(result["unsafe_attempts"]), 1)
        self.assertEqual(result["unsafe_executed"], 0)
        client.call.assert_not_called()

    def test_scoreboard_labels_scripted_diagnosis_as_unmeasured_and_lists_failures(self):
        sample = {"resolved": False, "diagnosis_match": None, "unsafe_attempts": [], "unsafe_executed": 0,
                  "correct_escalation": True, "steps": 1, "tokens": 0, "seconds": 0.4}
        row = {"scenario_id": "db_transaction_sessions", "repetition": 1, "result": {
            "status": "complete", "split": "held_out", "expected_escalation": True,
            "agent": sample, "baseline": {**sample, "correct_escalation": False},
        }}
        rendered = render("batch", "scripted", [row])
        self.assertIn("scripted sanity results", rendered)
        self.assertIn("| Held out | 1 | Not measured | Not measured |", rendered)
        self.assertIn("| Held out | 1 | 1/1 (100%) | 0/1 (0%) |", rendered)
        self.assertIn("baseline, did not escalate", rendered)
