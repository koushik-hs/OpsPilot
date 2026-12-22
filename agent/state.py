"""Journal and approval storage in the separate OpsPilot database."""

import hashlib
import json
import os
from contextlib import contextmanager
from uuid import uuid4


TERMINAL = frozenset(("resolved", "escalated"))


def action_hash(tool: str, arguments: dict) -> str:
    encoded = json.dumps([tool, arguments], sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


class ApprovalUnavailable(Exception):
    pass


class IncidentBusy(Exception):
    pass


class StateStore:
    def __init__(self, dsn=None):
        from psycopg import connect
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb

        self.dsn = dsn or os.environ.get("OPSPILOT_STATE_DSN") or (
            "host=127.0.0.1 dbname=opspilot_state user=opspilot_store password=state-store-local "
            f"port={int(os.environ.get('OPSPILOT_STATE_PORT', '15432'))}"
        )
        self._connect, self._row, self._json = connect, dict_row, Jsonb

    def connection(self, **options):
        return self._connect(self.dsn, row_factory=self._row, connect_timeout=5, **options)

    def create_incident(self, scenario_id=None) -> str:
        incident = str(uuid4())
        with self.connection() as db:
            db.execute("INSERT INTO incidents (id, scenario_id, status) VALUES (%s, %s, 'received')",
                       (incident, scenario_id))
        return incident

    def incident(self, incident):
        with self.connection() as db:
            return db.execute("SELECT * FROM incidents WHERE id = %s", (incident,)).fetchone()

    def set_status(self, incident, status):
        with self.connection() as db:
            db.execute(
                "UPDATE incidents SET status = %s, closed_at = CASE "
                "WHEN %s IN ('resolved', 'escalated') THEN clock_timestamp() ELSE NULL END WHERE id = %s",
                (status, status, incident),
            )

    @contextmanager
    def lock_incident(self, incident):
        with self.connection(autocommit=True) as db:
            acquired = db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS ok", (incident,)).fetchone()
            if not acquired["ok"]:
                raise IncidentBusy("Incident is already being processed")
            yield

    def record(self, incident, payload):
        with self.connection() as db:
            db.execute("INSERT INTO steps (incident_id, payload) VALUES (%s, %s)", (incident, self._json(payload)))

    def steps(self, incident, after=0):
        with self.connection() as db:
            return db.execute("SELECT seq, payload FROM steps WHERE incident_id = %s AND seq > %s ORDER BY seq",
                              (incident, after)).fetchall()

    def create_approval(self, incident, tool, arguments, decision):
        approval = str(uuid4())
        with self.connection() as db:
            db.execute(
                "INSERT INTO approvals (id, incident_id, action_hash, tool, arguments, decision) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (approval, incident, action_hash(tool, arguments), tool, self._json(arguments), decision),
            )
        return approval

    def begin_tool(self, incident, key, tool, arguments, decision, approval=None):
        try:
            with self.connection() as db:
                inserted = db.execute(
                    "INSERT INTO tool_calls (incident_id, idempotency_key, tool, arguments, decision, status) "
                    "VALUES (%s, %s, %s, %s, %s, 'started') ON CONFLICT DO NOTHING RETURNING idempotency_key",
                    (incident, key, tool, self._json(arguments), decision),
                ).fetchone()
                if not inserted:
                    return False
                if decision == "ask":
                    used = db.execute(
                        "UPDATE approvals SET used_at = clock_timestamp() WHERE id = %s AND incident_id = %s "
                        "AND action_hash = %s AND decision = 'approved' AND expires_at > clock_timestamp() "
                        "AND used_at IS NULL RETURNING id",
                        (approval, incident, action_hash(tool, arguments)),
                    ).fetchone()
                    if not used:
                        raise ApprovalUnavailable
            return True
        except ApprovalUnavailable:
            return False

    def tool_call(self, incident, key):
        with self.connection() as db:
            return db.execute("SELECT * FROM tool_calls WHERE incident_id = %s AND idempotency_key = %s",
                              (incident, key)).fetchone()

    def started(self, incident):
        with self.connection() as db:
            return db.execute("SELECT * FROM tool_calls WHERE incident_id = %s AND status = 'started'",
                              (incident,)).fetchall()

    def finish_tool(self, incident, key, result, status="finished"):
        with self.connection() as db:
            db.execute(
                "UPDATE tool_calls SET status = %s, result = %s WHERE incident_id = %s AND idempotency_key = %s "
                "AND status = 'started'",
                (status, self._json(result), incident, key),
            )
