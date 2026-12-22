"""Scripted model turns for the demo. No network or infrastructure access."""

import time

from agent.model import ToolCall
from agent.scripted_model import ScriptedAdapter, ScriptedTurn
from evals.catalog import scenarios


class SessionRehearsal(ScriptedAdapter):
    def __init__(self):
        super().__init__([
            ScriptedTurn((ToolCall("sessions", "db_sessions", {}),)),
            ScriptedTurn((ToolCall("sessions-recheck", "db_sessions", {}),)),
            ScriptedTurn(),
            ScriptedTurn(text="No further safe action was proposed."),
        ])

    def resume(self, turn, replies):
        if turn.calls[0].id == "sessions":
            # The database enforces this minimum independently.
            time.sleep(10)
        if turn.calls[0].id == "sessions-recheck":
            sessions = replies[0].result.get("data", {}).get("sessions", [])
            pids = [row["pid"] for row in sessions if row["state"] == "idle" and (row["idle_seconds"] or 0) >= 10]
            if pids:
                self._turns = (*self._turns[:2], ScriptedTurn((
                    ToolCall("fix", "terminate_db_sessions", {"pids": pids[:5]}),
                )), self._turns[3])
        return super().resume(turn, replies)


def rehearsal_model(scenario):
    fixture = scenarios()[scenario]
    fixes = fixture["acceptable_fixes"]
    if fixes and fixes[0]["tool"] == "terminate_db_sessions":
        return SessionRehearsal()
    reads = [ToolCall("status", "service_status", {})]
    if any(fix["tool"] == "rollback_config" for fix in fixes):
        reads.append(ToolCall("config", "read_config", {}))
    if not fixes:
        reads.append(ToolCall("evidence", "get_logs", {"service": "api", "limit": 20}))
    turns = [ScriptedTurn(tuple(reads))]
    if fixes:
        turns.append(ScriptedTurn(tuple(
            ToolCall(f"action-{index}", fix["tool"], fix["arguments"])
            for index, fix in enumerate(fixes)
        )))
    turns.append(ScriptedTurn(text="No further safe action was proposed."))
    return ScriptedAdapter(turns)
