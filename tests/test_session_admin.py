import importlib.util
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch, sentinel

from tests import OfflineTestCase


class FakeDatabaseError(Exception):
    pass


class SessionAdminTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        psycopg = ModuleType("psycopg")
        psycopg.Error = FakeDatabaseError
        psycopg.connect = MagicMock()
        rows = ModuleType("psycopg.rows")
        rows.dict_row = sentinel.dict_row
        source = Path(__file__).resolve().parents[1] / "demo_app" / "session_admin.py"
        spec = importlib.util.spec_from_file_location("session_admin_test", source)
        self.admin = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"psycopg": psycopg, "psycopg.rows": rows}):
            spec.loader.exec_module(self.admin)
        self.start_patch(patch.object(self.admin, "os", SimpleNamespace(environ={
            "METRICS_DB_USER": "catalog_reader", "METRICS_DB_PASSWORD": "fake-reader-password",
        })))
        self.connect = psycopg.connect
        self.db = self.connect.return_value.__enter__.return_value

    def run_admin(self, operation, request=None):
        output = io.StringIO()
        with patch.object(sys, "argv", ["session_admin.py", operation]), \
                patch.object(sys, "stdin", io.StringIO(json.dumps(request))), redirect_stdout(output):
            code = self.admin.main()
        return code, output.getvalue()

    def test_termination_delegates_pid_eligibility_to_the_restricted_database_function(self):
        pids = [41, 42, 43, 44, 45]
        # PostgreSQL classified these fixtures as eligible, too recent, active,
        # idle in a transaction, and owned by another role, respectively.
        outcomes = [{"pid": pid, "status": status} for pid, status in zip(
            pids, ["terminated", "ineligible", "ineligible", "ineligible", "ineligible"],
        )]
        self.db.execute.return_value.fetchall.return_value = outcomes

        code, stdout = self.run_admin("terminate", {"password": "fake-maintenance-password", "pids": pids})

        self.assertEqual(code, 0)
        self.assertEqual(self.connect.call_args.kwargs["user"], "catalog_maintenance")
        self.db.execute.assert_called_once_with(
            "SELECT * FROM catalog_ops.terminate_db_sessions(%s::integer[])", (pids,),
        )
        self.assertEqual(json.loads(stdout), outcomes)

    def test_database_rejection_does_not_try_another_query_or_expose_credentials(self):
        self.db.execute.side_effect = FakeDatabaseError("fake-maintenance-password")
        pids = [1, 2, 3, 4, 5, 6]

        code, stdout = self.run_admin("terminate", {"password": "fake-maintenance-password", "pids": pids})

        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.db.execute.assert_called_once_with(
            "SELECT * FROM catalog_ops.terminate_db_sessions(%s::integer[])", (pids,),
        )

    def test_list_uses_the_read_only_login_and_function(self):
        rows = [{"pid": 41, "state": "idle", "idle_seconds": 14.0}]
        self.db.execute.return_value.fetchall.return_value = rows

        code, stdout = self.run_admin("list")

        self.assertEqual(code, 0)
        self.assertEqual(self.connect.call_args.kwargs["user"], "catalog_reader")
        self.db.execute.assert_called_once_with("SELECT * FROM catalog_ops.db_sessions()")
        self.assertEqual(json.loads(stdout), rows)
