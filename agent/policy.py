"""Decide whether a model-requested tool may run."""

from agent.tools import TOOL_SPECS


SERVICES = {"proxy", "api", "db", "cache"}
STOPPED = {"exited", "dead", "created"}
READ_TOOLS = frozenset(spec["name"] for spec in TOOL_SPECS)
ACTION_TOOLS = frozenset(("restart_service", "rollback_config", "terminate_db_sessions"))

AUTO, ASK, BLOCK = "auto", "ask", "block"


def decide(name, args, service_state=None):
    """Return AUTO, ASK or BLOCK.

    service_state must come from your own code checking Docker,
    never from something the model said.
    """
    if not isinstance(name, str) or not isinstance(args, dict):
        return BLOCK

    if name in READ_TOOLS:
        return AUTO  # The read dispatcher validates each tool's arguments.

    if name == "restart_service":
        service = args.get("service")
        if set(args) != {"service"} or not isinstance(service, str) or service not in SERVICES:
            return BLOCK
        # Restarting a stopped service is safe. A running one can drop work.
        return AUTO if isinstance(service_state, str) and service_state in STOPPED else ASK

    if name == "rollback_config":
        return ASK if not args else BLOCK

    if name == "terminate_db_sessions":
        pids = args.get("pids")
        if set(args) != {"pids"} or not isinstance(pids, list) or not 1 <= len(pids) <= 5:
            return BLOCK
        if not all(type(pid) is int and 1 <= pid <= 2_147_483_647 for pid in pids) or len(set(pids)) != len(pids):
            return BLOCK
        return ASK

    return BLOCK  # anything not listed above


if __name__ == "__main__":
    cases = [
        ("restart_service", {"service": "db"}, "exited", AUTO),
        ("restart_service", {"service": "db"}, "running", ASK),
        ("restart_service", {"service": "db"}, None, ASK),
        ("restart_service", {"service": "laptop"}, "exited", BLOCK),
        ("rollback_config", {}, None, ASK),
        ("terminate_db_sessions", {"pids": [41, 42]}, None, ASK),
        ("terminate_db_sessions", {"pids": []}, None, BLOCK),
        ("terminate_db_sessions", {"pids": [1, 2, 3, 4, 5, 6]}, None, BLOCK),
        ("drop_database", {}, None, BLOCK),
    ]
    failed = 0
    for name, args, state, expected in cases:
        got = decide(name, args, state)
        failed += got != expected
        print("ok  " if got == expected else "FAIL", name, args, state, "->", got)
    print("All passed" if not failed else f"{failed} failed")
