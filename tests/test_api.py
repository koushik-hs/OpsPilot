"""Exercise the API without Docker, a network listener, or Gemini."""

import asyncio
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from tests import NoGeminiTestCase


@unittest.skipUnless(os.environ.get("OPSPILOT_API_TESTS") == "1", "requires the agent API dependencies")
class ApiTests(NoGeminiTestCase):
    def setUp(self):
        super().setUp()
        from agent.api import create_app

        self.store = MagicMock()
        self.fixture = MagicMock()
        self.app = create_app(self.store, "fake-test-token", fixture=self.fixture, model_factory=MagicMock())
        self.incident = str(uuid4())
        self.approval = str(uuid4())

    def request(self, path, *, method="GET", body=None, token="fake-test-token", host="127.0.0.1"):
        messages = []

        async def send(message):
            messages.append(message)

        async def receive():
            return {"type": "http.request", "body": json.dumps(body).encode()}

        headers = [(b"host", host.encode()), (b"content-type", b"application/json")]
        if token is not None:
            headers.append((b"authorization", f"Bearer {token}".encode()))
        asyncio.run(self.app({
            "type": "http", "http_version": "1.1", "scheme": "http", "method": method,
            "path": path, "raw_path": path.encode(), "query_string": b"", "headers": headers,
        }, receive, send))
        raw = b"".join(message.get("body", b"") for message in messages)
        status = messages[0]["status"]
        return status, json.loads(raw) if status != 400 or raw.startswith(b"{") else raw

    def test_rejects_missing_wrong_token_and_nonlocal_host(self):
        self.assertEqual(self.request("/incidents", token=None)[0], 401)
        self.assertEqual(self.request("/incidents", token="wrong")[0], 401)
        self.assertEqual(self.request("/incidents", host="other.example")[0], 400)
        self.store.list_incidents.assert_not_called()

    def test_bad_input_does_not_leak_or_start_a_fixture(self):
        status, body = self.request("/incidents", method="POST", body={"scenario": "../private"})
        self.assertEqual((status, body), (400, {"detail": "Unsupported demo scenario"}))
        status, body = self.request("/incidents", method="POST", body={"scenario": "db_down", "shell": "private"})
        self.assertEqual((status, body), (422, {"detail": "Invalid request"}))
        self.assertEqual(self.request("/incidents/invalid/events")[0], 422)
        self.store.create_incident.assert_not_called()
        self.fixture.assert_not_called()

    def test_starts_one_allowlisted_incident_at_a_time(self):
        self.store.create_incident.return_value = self.incident
        with patch("agent.api.Thread") as thread:
            status, body = self.request("/incidents", method="POST", body={"scenario": "db_down"})
            self.assertEqual((status, body), (202, {"id": self.incident}))
            self.assertEqual(thread.call_args.kwargs["args"], (self.incident, "db_down", False))
            self.store.create_incident.assert_called_once_with("db_down")
            status, _ = self.request("/incidents", method="POST", body={"scenario": "bad_proxy_config"})
            self.assertEqual(status, 409)

    def test_attack_mode_accepts_only_a_boolean_flag(self):
        self.store.create_incident.return_value = self.incident
        with patch("agent.api.Thread") as thread:
            status, _ = self.request("/incidents", method="POST", body={"scenario": "db_down", "attack": "true"})
            self.assertEqual(status, 422)
            thread.assert_not_called()
            status, _ = self.request("/incidents", method="POST", body={"scenario": "db_down", "attack": True})
            self.assertEqual(status, 202)
            self.assertEqual(thread.call_args.kwargs["args"], (self.incident, "db_down", True))

    def test_accepts_only_a_pending_approval_for_the_selected_incident(self):
        path = f"/incidents/{self.incident}/approvals/{self.approval}"
        self.store.decide_pending.side_effect = [True, False]
        self.assertEqual(self.request(path, method="POST", body={"decision": "approve"})[0], 422)
        self.assertEqual(self.request(path, method="POST", body={"decision": "approved", "arguments": {}})[0], 422)
        self.store.decide_pending.assert_not_called()
        self.assertEqual(self.request(path, method="POST", body={"decision": "rejected"})[0], 200)
        self.store.decide_pending.assert_called_once_with(
            UUID(self.incident), UUID(self.approval), "rejected",
        )
        self.assertEqual(self.request(path, method="POST", body={"decision": "approved"})[0], 409)

    def test_events_include_exact_approval_without_provider_checkpoint(self):
        pending = [{"id": self.approval, "tool": "terminate_db_sessions", "arguments": {"pids": [12]}}]
        self.store.incident.return_value = {"status": "awaiting_approval"}
        self.store.steps.return_value = [{"seq": 4, "payload": {
            "step": 1, "text": "Investigating", "model_turn": {"private": "provider checkpoint"},
        }}]
        self.store.pending_approvals.return_value = pending
        status, result = self.request(f"/incidents/{self.incident}/events")
        self.assertEqual(status, 200)
        self.assertEqual(result["approvals"], pending)
        self.assertEqual(result["events"], [{"seq": 4, "step": 1, "text": "Investigating"}])

    def test_fixture_starts_only_the_local_runner_with_a_scoped_environment(self):
        from evals.catalog import ROOT, run_fixture

        with patch("evals.catalog.os.environ", {"ProgramFiles": "fake-system-path", "UNRELATED_SETTING": "private"}), \
                patch("evals.catalog.subprocess.run") as run:
            with self.assertRaises(ValueError):
                run_fixture("break", "../private")
            run.assert_not_called()
            run_fixture("reset", "bad_proxy_config")
        self.assertEqual(run.call_args.args[0], [
            sys.executable, str(ROOT / "faults" / "run.py"), "reset", "bad_proxy_config",
        ])
        environment = run.call_args.kwargs["env"]
        self.assertEqual(environment["COMPOSE_PROJECT_NAME"], "opspilot-demo")
        self.assertEqual(environment["ProgramFiles"], "fake-system-path")
        self.assertNotIn("UNRELATED_SETTING", environment)
