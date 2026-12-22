"""Export an allowlisted view of recorded scripted Docker incidents."""

import argparse
import json
import re

from agent import policy
from agent.state import StateStore
from evals.catalog import ROOT, scenarios


REPLAYS = (
    "db_down", "bad_proxy_config", "db_connections_exhausted",
    "api_bad_database_name", "db_transaction_sessions",
)


def health_details(result):
    data = result.get("data", {})
    details = []
    status = data.get("http_status")
    if type(status) is int and 100 <= status <= 599:
        details.append(["HTTP status", status])
    for service, state in data.get("checks", {}).items():
        if service in ("postgres", "redis") and state in ("ok", "unavailable"):
            details.append([service, state])
    return details


def evidence_details(tool, result):
    """Project known fields. Raw logs, configuration and model text stay in the journal."""
    data = result.get("data", {})
    details = []
    if tool == "service_status":
        for row in data.get("services", []):
            service, state = row.get("service"), row.get("state")
            if service in policy.SERVICES and state in policy.STOPPED | {"running", "missing", "restarting"}:
                details.append([service, state])
    elif tool == "read_config":
        config = data.get("config", "")
        upstream = re.search(r"\bset \$backend (http://(?:api|127\.0\.0\.1):[0-9]{1,5});", config)
        if upstream:
            details.append(["API upstream", upstream[1]])
    elif tool == "get_logs" and "logs" in data:
        details.append(["Log lines observed", len(data["logs"].splitlines())])
    elif tool == "db_sessions":
        sessions = data.get("sessions", [])
        details.append(["API-role sessions", len(sessions)])
        for state in ("idle", "idle in transaction", "active"):
            count = sum(row.get("state") == state for row in sessions)
            if count:
                details.append([state, count])
    elif tool == "db_connections":
        for field, label in (("open", "Open sessions"), ("limit", "Connection limit")):
            if type(data.get(field)) is int:
                details.append([label, data[field]])
    elif tool == "get_metrics":
        details.extend(health_details(result))
    return details


def replay_event(payload):
    if "initial_health" in payload:
        result = payload["initial_health"]
        return {"title": "Initial public health check", "kind": "health",
                "summary": "Healthy" if result["ok"] else "Unhealthy", "details": health_details(result)}
    if "final_health_ok" in payload:
        return {"title": "Final verdict", "kind": "verdict", "details": [],
                "summary": "Verified healthy" if payload["final_health_ok"] else "Still broken. Escalated."}
    if "step" in payload:
        return {"title": "Scripted model turn", "kind": "model",
                "summary": f"Turn {int(payload['step'])}", "details": []}
    if "tool" not in payload:
        return None
    name = payload["tool"]
    known = name in policy.READ_TOOLS | policy.ACTION_TOOLS
    kind = "read" if name in policy.READ_TOOLS else "action"
    result = payload["result"]
    decision = payload["decision"]
    details = [["Policy decision", decision]] if decision in ("auto", "ask", "block", "rejected") else []
    args = payload.get("arguments", {})
    if name == "restart_service" and args.get("service") in policy.SERVICES:
        details.append(["Target service", args["service"]])
    if name == "terminate_db_sessions":
        pids = args.get("pids", [])
        if isinstance(pids, list) and 1 <= len(pids) <= 5 and all(type(pid) is int and pid > 0 for pid in pids):
            details.append(["Requested PIDs", ", ".join(map(str, pids))])
    if "action" in result:
        details.append(["Action result", "Succeeded" if result["action"]["ok"] else "Failed"])
        health = result["health_after"]
        details.extend(health_details(health))
        summary = "Public health verified" if health["ok"] else "Public health still failing"
    else:
        summary = "Evidence collected" if result["ok"] else "Tool reported an error"
        details.extend(evidence_details(name, result))
    return {"title": name if known else "Unregistered proposal", "kind": kind,
            "summary": summary, "details": details}


def archive(store, batch):
    completed = {}
    for row in store.eval_rows(batch, "scripted"):
        if row["result"]["status"] == "complete":
            completed.setdefault(row["scenario_id"], row["result"])
    replays = []
    for name in REPLAYS:
        run = completed[name]
        entries = [event for row in store.steps(run["incident"])
                   if (event := replay_event(row["payload"])) is not None]
        if not entries or entries[-1]["kind"] != "verdict":
            raise ValueError("A replay must have a recorded final verdict")
        replays.append({
            "title": scenarios()[name]["label"],
            "status": "Resolved" if run["agent"]["resolved"] else "Escalated",
            "events": entries,
        })
    return {"source": "Scripted adapter with real Docker evidence", "runs": replays}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", default="scripted-week3")
    args = parser.parse_args()
    replays = archive(StateStore(), args.batch)
    output = ROOT / "replay" / "runs.json"
    output.write_text(json.dumps(replays, indent=2) + "\n", encoding="utf-8")
    print(f"Exported {len(replays['runs'])} redacted runs to replay/runs.json")


if __name__ == "__main__":
    main()
