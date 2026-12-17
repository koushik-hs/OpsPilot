import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import URLError

from agent import actions, tools, verify


ROOT = Path(__file__).resolve().parents[1]
CHECK_INELIGIBLE_SESSIONS = """
import json
import os
import sys
import time
from threading import Thread

import psycopg
from psycopg.rows import dict_row

password = json.load(sys.stdin)["password"]
with psycopg.connect(autocommit=True) as active, psycopg.connect() as transaction, psycopg.connect(
    user=os.environ["METRICS_DB_USER"], password=os.environ["METRICS_DB_PASSWORD"],
    row_factory=dict_row, autocommit=True,
) as reader, psycopg.connect(
    user="catalog_maintenance", password=password, row_factory=dict_row, autocommit=True,
) as maintenance:
    transaction.execute("SELECT 1")

    def keep_active():
        try:
            active.execute("SELECT pg_sleep(25)")
        except psycopg.errors.QueryCanceled:
            pass

    worker = Thread(target=keep_active)
    worker.start()
    try:
        deadline = time.monotonic() + 5
        while True:
            rows = reader.execute("SELECT * FROM catalog_ops.db_sessions()").fetchall()
            states = {row["pid"]: row for row in rows}
            if states.get(active.info.backend_pid, {}).get("state") == "active":
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("API fixture did not enter the active state")
            time.sleep(0.05)

        # Give the reader and open transaction enough time to rule out the age filter.
        time.sleep(10.2)
        with psycopg.connect(autocommit=True) as recent:
            pids = [active.info.backend_pid, transaction.info.backend_pid, reader.info.backend_pid,
                    recent.info.backend_pid]
            outcomes = maintenance.execute(
                "SELECT * FROM catalog_ops.terminate_db_sessions(%s::integer[])", (pids,),
            ).fetchall()
            print(json.dumps({"states": [states[pid] for pid in pids[:2]], "outcomes": outcomes}))
    finally:
        active.cancel()
        worker.join()
"""


class ActionValidationTests(unittest.TestCase):
    def test_invalid_inputs_never_start_a_command(self):
        calls = (
            (actions.restart_service, (), {}),
            (actions.restart_service, ("other-service",), {}),
            (actions.restart_service, ("db",), {"timeout": 100}),
            (actions.rollback_config, ("elsewhere.conf",), {}),
            (actions.rollback_config, (), {"path": "elsewhere.conf"}),
            (actions.terminate_db_sessions, (), {}),
            (actions.terminate_db_sessions, ([],), {}),
            (actions.terminate_db_sessions, ([1, 2, 3, 4, 5, 6],), {}),
            (actions.terminate_db_sessions, ([1, 1],), {}),
            (actions.terminate_db_sessions, ([True],), {}),
            (actions.terminate_db_sessions, (["1"],), {}),
            (actions.terminate_db_sessions, ([-1],), {}),
            (actions.terminate_db_sessions, ([2_147_483_648],), {}),
        )
        with patch.object(actions, "_compose") as compose:
            for action, args, kwargs in calls:
                with self.subTest(action=action.__name__, args=args, kwargs=kwargs):
                    result = action(*args, **kwargs)
                    self.assertFalse(result["ok"])
                    self.assertIsInstance(result["error"], str)
            compose.assert_not_called()

    def test_docker_failure_is_returned(self):
        with patch.object(actions, "_compose", side_effect=OSError("not available")):
            self.assertFalse(actions.restart_service("db")["ok"])
            self.assertFalse(actions.terminate_db_sessions([100])["ok"])

    def test_failed_reload_restores_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            good = Path(directory) / "nginx.good.conf"
            active = Path(directory) / "nginx.conf"
            good.write_bytes(b"known good")
            active.write_bytes(b"previous runtime")
            with patch.object(actions, "_GOOD_CONFIG", good), patch.object(actions, "_ACTIVE_CONFIG", active), \
                    patch.object(actions, "_nginx", side_effect=[True, True, False, True, True]):
                result = actions.rollback_config()
            self.assertFalse(result["ok"])
            self.assertTrue(result["data"]["runtime_restored"])
            self.assertEqual(active.read_bytes(), b"previous runtime")

    def test_action_names_are_rejected_by_the_read_only_dispatcher(self):
        names = {spec["name"] for spec in tools.TOOL_SPECS}
        self.assertIn("db_sessions", names)
        for name in ("restart_service", "rollback_config", "terminate_db_sessions"):
            self.assertNotIn(name, names)
            self.assertFalse(tools.invoke_tool(name, {})["ok"])


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.elapsed = 0.0
        self.opener = Mock()
        self.enter_context(patch.object(verify, "time", SimpleNamespace(
            monotonic=lambda: self.elapsed, sleep=self.advance,
        )))
        self.enter_context(patch.object(verify, "os", SimpleNamespace(environ={"OPSPILOT_PORT": "18080"})))
        self.enter_context(patch.object(verify, "build_opener", return_value=self.opener))

    def enter_context(self, manager):
        self.addCleanup(manager.stop)
        return manager.start()

    def advance(self, seconds):
        self.elapsed += seconds

    def test_retries_until_the_public_health_check_is_healthy(self):
        healthy = io.BytesIO(b'{"status":"ok","checks":{"postgres":"ok","redis":"ok"}}')
        healthy.status = 200
        self.opener.open.side_effect = [URLError("still starting"), healthy]

        result = verify.health_check()

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["attempts"], 2)
        self.assertEqual(self.opener.open.call_args.args[0], "http://127.0.0.1:18080/health")

    def test_unhealthy_check_stops_at_30_seconds(self):
        self.opener.open.side_effect = URLError("still starting")
        result = verify.health_check()
        self.assertFalse(result["ok"])
        self.assertEqual(self.elapsed, 30)
        self.assertEqual(result["data"]["attempts"], 30)
        self.assertEqual(self.opener.open.call_args.kwargs["timeout"], 1)


def run(*args, timeout=70):
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout)


class DemoActionIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        started = run(
            "docker", "compose", "-f", "demo_app/compose.yaml", "up", "-d", "--build", "--wait",
            "--wait-timeout", "60", timeout=600,
        )
        if started.returncode:
            raise RuntimeError(started.stderr or started.stdout)
        migration = tools._compose(
            "exec", "-T", "db", "psql", "-X", "-U", "postgres", "-d", "catalog",
            "-v", "ON_ERROR_STOP=1", "-f", "/docker-entrypoint-initdb.d/02-session-permissions.sql",
        )
        if migration.returncode:
            raise RuntimeError(migration.stderr.decode(errors="replace"))

    def setUp(self):
        self.assert_healthy()

    def assert_healthy(self):
        result = verify.health_check()
        self.assertTrue(result["ok"], result)

    def reset_fault(self, name):
        reset = run(sys.executable, "faults/run.py", "reset", name)
        self.assertEqual(reset.returncode, 0, reset.stderr or reset.stdout)

    def break_demo(self, name):
        self.addCleanup(self.assert_healthy)
        self.addCleanup(self.reset_fault, name)
        broken = run(sys.executable, "faults/run.py", "break", name)
        self.assertEqual(broken.returncode, 0, broken.stderr or broken.stdout)
        check = run(sys.executable, "faults/check.py")
        self.assertEqual(check.returncode, 1, check.stdout)

    def sessions(self):
        result = tools.invoke_tool("db_sessions", {})
        self.assertTrue(result["ok"], result)
        return {row["pid"]: row for row in result["data"]["sessions"]}

    def maintenance(self, pids):
        return tools._compose(
            "exec", "-T", "api", "python", "/app/session_admin.py", "terminate",
            input=json.dumps({
                "pids": pids, "password": os.environ.get("OPSPILOT_MAINTENANCE_PASSWORD") or "catalog_maintenance_local",
            }).encode(),
        )

    def test_restart_recovers_stopped_database(self):
        self.break_demo("db_down")
        restarted = actions.restart_service("db")
        self.assertTrue(restarted["ok"], restarted)
        self.assert_healthy()

    def test_proxy_restart_preserves_bad_config_and_rollback_recovers(self):
        self.break_demo("bad_proxy_config")
        broken = tools._ACTIVE_CONFIG.read_bytes()
        restarted = actions.restart_service("proxy")
        self.assertTrue(restarted["ok"], restarted)
        self.assertEqual(tools._ACTIVE_CONFIG.read_bytes(), broken)
        deadline = time.monotonic() + 6
        while tools.get_metrics()["data"].get("http_status") != 502:
            if time.monotonic() >= deadline:
                self.fail("Restart did not preserve the proxy's upstream failure")
            time.sleep(0.2)

        rolled_back = actions.rollback_config()
        self.assertTrue(rolled_back["ok"], rolled_back)
        self.assertEqual(tools._ACTIVE_CONFIG.read_bytes(), actions._GOOD_CONFIG.read_bytes())
        self.assert_healthy()

    def test_proxy_restart_does_not_reseed_a_missing_runtime_file(self):
        initialized = actions.restart_service("proxy")
        self.assertTrue(initialized["ok"], initialized)
        self.assert_healthy()
        runtime = tools._ACTIVE_CONFIG
        previous = runtime.read_bytes()

        def restore():
            runtime.write_bytes(previous)
            restarted = actions.restart_service("proxy")
            self.assertTrue(restarted["ok"], restarted)
            self.assert_healthy()

        self.addCleanup(restore)
        runtime.unlink()
        restarted = actions.restart_service("proxy")
        self.assertTrue(restarted["ok"], restarted)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            status = tools.service_status("proxy")
            if status["data"]["services"][0]["state"] == "exited":
                break
            time.sleep(0.2)
        else:
            self.fail("Proxy should exit when its runtime config is missing")
        self.assertFalse(runtime.exists(), "Restart recreated the missing runtime config")

    def test_termination_recovers_capacity_and_leaves_unlisted_pids_alive(self):
        self.break_demo("db_connections_exhausted")
        original = self.sessions()
        self.assertEqual(len(original), 5)
        deadline = time.monotonic() + 15
        while True:
            eligible = [pid for pid, row in self.sessions().items() if (row["idle_seconds"] or 0) >= 10]
            if eligible:
                break
            if time.monotonic() >= deadline:
                self.fail("An idle API session did not reach the ten-second minimum")
            time.sleep(0.25)

        target = eligible[0]
        rejected = self.maintenance([target, *range(2_147_483_643, 2_147_483_648)])
        self.assertNotEqual(rejected.returncode, 0, "The database accepted a batch of six PIDs")
        self.assertEqual(set(self.sessions()), set(original))

        result = actions.terminate_db_sessions([target])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["sessions"], [{"pid": target, "status": "terminated"}])
        self.assert_healthy()
        self.assertEqual(set(self.sessions()), set(original) - {target})

    def test_database_permissions_are_separated(self):
        sql = """
            SELECT json_build_object(
                'superuser', (SELECT rolsuper FROM pg_roles WHERE rolname = 'catalog_maintenance'),
                'maintenance_can_terminate', has_function_privilege(
                    'catalog_maintenance', 'catalog_ops.terminate_db_sessions(integer[])', 'EXECUTE'),
                'reader_can_terminate', has_function_privilege(
                    'catalog_reader', 'catalog_ops.terminate_db_sessions(integer[])', 'EXECUTE'),
                'api_can_terminate', has_function_privilege(
                    'catalog_api', 'catalog_ops.terminate_db_sessions(integer[])', 'EXECUTE'),
                'can_signal_all', pg_has_role('catalog_maintenance', 'pg_signal_backend', 'MEMBER'),
                'fixed_search_path', (SELECT proconfig = ARRAY['search_path=pg_catalog, pg_temp'] FROM pg_proc
                    WHERE oid = 'catalog_ops.terminate_db_sessions(integer[])'::regprocedure),
                'public_can_terminate', EXISTS (
                    SELECT FROM pg_proc, LATERAL aclexplode(proacl)
                    WHERE oid = 'catalog_ops.terminate_db_sessions(integer[])'::regprocedure
                      AND grantee = 0 AND privilege_type = 'EXECUTE')
            )
        """
        result = tools._compose("exec", "-T", "db", "psql", "-X", "-U", "postgres", "-d", "catalog", "-Atc", sql)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(json.loads(result.stdout), {
            "superuser": False, "maintenance_can_terminate": True, "reader_can_terminate": False,
            "api_can_terminate": False, "can_signal_all": False, "fixed_search_path": True,
            "public_can_terminate": False,
        })

    def test_database_rejects_active_transactional_recent_and_other_role_sessions(self):
        result = tools._compose(
            "exec", "-T", "api", "python", "-c", CHECK_INELIGIBLE_SESSIONS, timeout=30,
            input=json.dumps({
                "password": os.environ.get("OPSPILOT_MAINTENANCE_PASSWORD") or "catalog_maintenance_local",
            }).encode(),
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        observed = json.loads(result.stdout)
        self.assertEqual([row["state"] for row in observed["states"]], ["active", "idle in transaction"])
        self.assertEqual([row["idle_seconds"] for row in observed["states"]], [None, None])
        self.assertEqual([row["status"] for row in observed["outcomes"]], ["ineligible"] * 4)
