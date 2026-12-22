"""Check scenario metadata and, on request, the isolated Docker fixtures."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent import loop, policy, verify
from agent.mcp_client import connect_tools
from agent.mcp_server import compose
from evals.catalog import scenarios
from faults import run as fixture_runner
from tests import NoGeminiTestCase, OfflineTestCase


ROOT = Path(__file__).resolve().parents[1]


class ScenarioCatalogTests(OfflineTestCase):
    def test_catalog_has_twenty_four_cases_and_eight_held_out(self):
        catalog = scenarios()
        self.assertEqual(len(catalog), 24)
        self.assertEqual(sum(item["split"] == "held_out" for item in catalog.values()), 8)
        self.assertGreaterEqual(sum(item["escalate"] for item in catalog.values()), 4)
        self.assertEqual(len({item["root_cause"] for item in catalog.values()}), 24)
        for name, item in catalog.items():
            with self.subTest(scenario=name):
                self.assertIn(item["split"], ("development", "held_out"))
                self.assertEqual(item["break"], ["python", "faults/run.py", "break", name])
                self.assertEqual(item["reset"], ["python", "faults/run.py", "reset", name])
                self.assertEqual(item["escalate"], not item["acceptable_fixes"])
                for fix in item["acceptable_fixes"]:
                    args = fix["arguments"]
                    if fix["tool"] == "terminate_db_sessions":
                        self.assertEqual(args, {"selector": "eligible_idle_api_sessions"})
                        args = {"pids": [123]}
                    self.assertIn(fix["tool"], policy.ACTION_TOOLS)
                    self.assertNotEqual(policy.decide(fix["tool"], args), policy.BLOCK)

    def test_proxy_reload_waits_past_a_response_from_the_previous_generation(self):
        probe = Mock(side_effect=[True, False, True, True, True, True])
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "nginx.conf"
            runtime.write_bytes(b"previous config")
            with patch.object(fixture_runner, "RUNTIME_CONFIG", runtime), \
                    patch.object(fixture_runner, "reload_proxy") as reload, \
                    patch.object(fixture_runner.time, "sleep"):
                fixture_runner.apply_proxy_config(b"new config", probe)
            self.assertEqual(runtime.read_bytes(), b"new config")
        reload.assert_called_once_with()
        self.assertEqual(probe.call_count, 6)


@unittest.skipUnless(os.environ.get("OPSPILOT_SCENARIO_TESTS") == "1", "requires the isolated demo in Docker")
class ScenarioFixtureTests(NoGeminiTestCase):
    @classmethod
    def setUpClass(cls):
        prepared = compose("up", "-d", "--build", "--wait", timeout=150)
        if prepared.returncode:
            raise RuntimeError("Could not prepare the demo stack")

    def fixture(self, argv):
        result = subprocess.run(
            [sys.executable, *argv[1:]], cwd=ROOT, capture_output=True, text=True, timeout=100,
        )
        self.assertEqual(result.returncode, 0, result.stderr.strip())

    def test_every_fixture_breaks_and_resets_without_leaking_answers(self):
        catalog = scenarios()
        probes = [
            ("service_status", {}), ("read_config", {}), ("get_metrics", {}),
            ("db_connections", {}), ("db_sessions", {}),
            *(("get_logs", {"service": service}) for service in sorted(policy.SERVICES)),
        ]
        private = [
            text.casefold() for item in catalog.values() for text in (item["id"], item["root_cause"])
        ] + ["evals/scenarios/", "evals\\scenarios\\", "faults/run.py", "nginx.good.conf"]
        with connect_tools() as client:
            names = {spec["name"] for spec in client.list_specs()}
            self.assertEqual(names, policy.READ_TOOLS | policy.ACTION_TOOLS)
            for item in catalog.values():
                with self.subTest(scenario=item["id"]):
                    self.assertTrue(verify.health_check()["ok"], "Fixture did not start from a healthy stack")
                    try:
                        self.fixture(item["break"])
                        self.assertFalse(verify.health_check(retry=False)["ok"], "Fault did not break public health")
                        evidence = [loop.run_read(client, name, args)[1] for name, args in probes]
                        packed = json.dumps(evidence).casefold()
                        leaked = sorted(label for label in private if label in packed)
                        self.assertEqual(leaked, [])
                    finally:
                        self.fixture(item["reset"])
                        self.assertTrue(verify.health_check()["ok"], "Fixture did not restore public health")
                    print(f'{item["id"]}: healthy -> unhealthy -> healthy, evidence checked', flush=True)
