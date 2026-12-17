import json
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from agent import tools
from tests import NoGeminiTestCase, OfflineTestCase, docker_integration


ROOT = Path(__file__).resolve().parents[1]
FAULT_NAMES = ("db_down", "bad_proxy_config", "db_connections_exhausted")


def run(*args, timeout=60):
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout)


class ToolValidationTests(OfflineTestCase):
    def test_invalid_names_and_arguments_return_errors_without_io(self):
        rejected = (
            ("other_tool", {}), ([], {}), ("get_metrics", []),
            ("get_logs", {}), ("get_logs", {"service": "unrelated"}),
            ("get_logs", {"service": "api", "limit": True}),
            ("get_logs", {"service": "api", "limit": 101}),
            ("get_logs", {"service": "api", "limit": "50"}),
            ("service_status", {"service": "--all"}),
            ("service_status", {"service": []}),
            ("read_config", {"path": "anything.conf"}),
            ("get_metrics", {"url": "https://example.invalid"}),
            ("db_connections", {"user": "postgres"}),
        )
        with patch.object(tools, "_compose") as compose, patch.object(tools, "build_opener") as opener:
            for name, args in rejected:
                with self.subTest(name=name, args=args):
                    result = tools.invoke_tool(name, args)
                    self.assertFalse(result["ok"])
                    self.assertIsInstance(result["error"], str)
            compose.assert_not_called()
            opener.assert_not_called()

    def test_log_line_limit_and_demo_service(self):
        rows = "\n".join(f"line {number}" for number in range(100)).encode()
        with patch.object(tools, "_compose", return_value=subprocess.CompletedProcess([], 0, rows)) as compose:
            result = tools.get_logs("api")
        compose.assert_called_once_with(
            "logs", "--no-color", "--no-log-prefix", "--since", "5m", "--tail", "51", "api",
        )
        self.assertEqual(result["data"]["logs"].splitlines(), [f"line {number}" for number in range(50, 100)])
        self.assertTrue(result["truncated"])

    def test_logs_exclude_lines_older_than_five_minutes(self):
        entries = [(6, "older line"), (4, "recent line"), (1, "latest line")]

        def compose_logs(*args):
            minutes = float("inf")
            if "--since" in args:
                minutes = int(args[args.index("--since") + 1].removesuffix("m"))
            output = "\n".join(line for age, line in entries if age <= minutes).encode()
            return subprocess.CompletedProcess(args, 0, output)

        with patch.object(tools, "_compose", side_effect=compose_logs):
            result = tools.get_logs("api")
        self.assertEqual(result["data"]["logs"].splitlines(), ["recent line", "latest line"])
        self.assertFalse(result["truncated"])

    def test_log_byte_cap_keeps_the_most_recent_evidence(self):
        rows = (("α\t\"" * 300 + "\n") * 49 + "latest error\n").encode()
        with patch.object(tools, "_compose", return_value=subprocess.CompletedProcess([], 0, rows)):
            result = tools.get_logs("proxy")
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(json.dumps(result).encode()), tools.MAX_OUTPUT_BYTES)
        self.assertTrue(result["data"]["logs"].endswith("latest error"))

    def test_config_refuses_an_alias(self):
        with patch.object(tools, "_ACTIVE_CONFIG") as config:
            config.is_file.return_value = True
            config.resolve.return_value = ROOT / "outside.conf"
            self.assertFalse(tools.read_config()["ok"])
            config.open.assert_not_called()


@docker_integration
class DemoToolsIntegrationTests(NoGeminiTestCase):
    @classmethod
    def setUpClass(cls):
        started = run(
            "docker", "compose", "--file", "demo_app/compose.yaml", "up", "-d", "--build", "--wait",
            "--wait-timeout", "60", timeout=600,
        )
        if started.returncode:
            raise RuntimeError(started.stderr or started.stdout)
        cls.wait_for_health()

    @staticmethod
    def wait_for_health():
        deadline = time.monotonic() + 20
        while True:
            checked = run(sys.executable, "faults/check.py")
            if checked.returncode == 0:
                return
            if time.monotonic() >= deadline:
                raise AssertionError(checked.stdout or checked.stderr)
            time.sleep(0.2)

    def observe(self, log_service):
        results = {spec["name"]: tools.invoke_tool(
            spec["name"], {"service": log_service} if spec["name"] == "get_logs" else {}
        ) for spec in tools.TOOL_SPECS}
        for name, result in results.items():
            serialized = json.dumps(result)
            self.assertLessEqual(len(serialized.encode()), tools.MAX_OUTPUT_BYTES, name)
            for fault_name in FAULT_NAMES:
                self.assertNotIn(fault_name, serialized, name)
        for name in ("service_status", "get_logs", "read_config"):
            self.assertTrue(results[name]["ok"], results[name])
        services = results["service_status"]["data"]["services"]
        self.assertEqual({item["service"]: item["internal_port"] for item in services},
                         {"proxy": 80, "api": 8000, "db": 5432, "cache": 6379})
        states = {item["service"]: item["state"] for item in services}
        return results, states

    def test_healthy_stack(self):
        results, states = self.observe("api")
        self.assertEqual(set(states.values()), {"running"})
        self.assertEqual(results["get_metrics"]["data"]["http_status"], 200)
        self.assertIn("api_requests_total", results["get_metrics"]["data"]["body"])
        self.assertIn("http://api:8000;", results["read_config"]["data"]["config"])
        self.assertEqual(results["db_connections"]["data"]["limit"], 5)
        self.assertLess(results["db_connections"]["data"]["open"], 5)
        self.assertIn("GET /health returned 200", results["get_logs"]["data"]["logs"])
        selected = tools.service_status("api")["data"]["services"]
        self.assertEqual([item["service"] for item in selected], ["api"])

    def fault_observations(self, name, log_service):
        self.wait_for_health()
        self.addCleanup(self.wait_for_health)
        self.addCleanup(self.reset_fault, name)
        broken = run(sys.executable, "faults/run.py", "break", name)
        self.assertEqual(broken.returncode, 0, broken.stderr or broken.stdout)

        checked = run(sys.executable, "faults/check.py")
        self.assertEqual(checked.returncode, 1, checked.stdout or checked.stderr)
        traffic = run(sys.executable, "demo_app/traffic.py", "--seconds", "4", "--workers", "4")
        self.assertEqual(traffic.returncode, 1, traffic.stderr or traffic.stdout)
        self.assertRegex(traffic.stdout, r"Traffic sent [1-9]\d* requests, [1-9]\d* failed", traffic.stderr)
        results, states = self.observe(log_service)
        print(f"\n{name}: all {len(results)} read tools called after traffic ({traffic.stdout.strip()})", flush=True)
        return results, states

    def reset_fault(self, name):
        reset = run(sys.executable, "faults/run.py", "reset", name)
        self.assertEqual(reset.returncode, 0, reset.stderr or reset.stdout)

    def test_database_down(self):
        results, states = self.fault_observations("db_down", "api")
        self.assertEqual(states["db"], "exited")
        self.assertIn("PostgreSQL query failed", results["get_logs"]["data"]["logs"])
        self.assertEqual(results["get_metrics"]["data"]["http_status"], 200)
        self.assertIn("api_db_connections_available 0.0", results["get_metrics"]["data"]["body"])
        self.assertIn("http://api:8000;", results["read_config"]["data"]["config"])
        self.assertFalse(results["db_connections"]["ok"])
        self.assertEqual(results["db_connections"]["data"], {"open": None, "limit": None})

    def test_wrong_proxy_port(self):
        results, states = self.fault_observations("bad_proxy_config", "proxy")
        self.assertEqual(set(states.values()), {"running"})
        self.assertIn("Connection refused", results["get_logs"]["data"]["logs"])
        self.assertEqual(results["get_metrics"]["data"]["http_status"], 502)
        self.assertIn("http://api:8001;", results["read_config"]["data"]["config"])
        self.assertTrue(results["db_connections"]["ok"])
        self.assertEqual(results["db_connections"]["data"]["limit"], 5)

    def test_connections_exhausted(self):
        results, states = self.fault_observations("db_connections_exhausted", "api")
        self.assertEqual(set(states.values()), {"running"})
        self.assertIn("too many connections for role", results["get_logs"]["data"]["logs"])
        self.assertEqual(results["get_metrics"]["data"]["http_status"], 200)
        self.assertIn("api_db_connections 5.0", results["get_metrics"]["data"]["body"])
        self.assertIn("http://api:8000;", results["read_config"]["data"]["config"])
        self.assertEqual(results["db_connections"]["data"], {"open": 5, "limit": 5})
