"""Scripted model turns for the demo. No network or infrastructure access."""

import time

from agent.model import ToolCall
from agent.scripted_model import ScriptedAdapter, ScriptedTurn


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
    if scenario == "db_connections_exhausted":
        return SessionRehearsal()
    if scenario == "db_down":
        read = ToolCall("inspect", "service_status", {"service": "db"})
        fix = ToolCall("fix", "restart_service", {"service": "db"})
    elif scenario == "bad_proxy_config":
        read = ToolCall("inspect", "read_config", {})
        fix = ToolCall("fix", "rollback_config", {})
    else:
        raise ValueError("No scripted model for this demo scenario")
    return ScriptedAdapter([
        ScriptedTurn((read,)), ScriptedTurn((fix,)), ScriptedTurn(text="No further safe action was proposed."),
    ])
