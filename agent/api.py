"""Loopback operator API for rehearsing incidents in the isolated demo."""

import argparse
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from threading import Lock, Thread
from typing import Literal, Optional
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware

from agent import loop, verify
from agent.state import StateStore
from evals.catalog import scenarios as scenario_catalog


ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = {name: item["label"] for name, item in scenario_catalog().items()}


class StartIncident(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario: str


class DecideApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approved", "rejected"]


def run_fixture(operation, scenario):
    """Only the fixed fault runner gets to receive an operator scenario ID."""
    if operation not in ("break", "reset") or scenario not in SCENARIOS:
        raise ValueError("Unsupported demo fixture")
    env = {name: os.environ[name] for name in (
        "PATH", "SystemRoot", "SystemDrive", "ProgramFiles", "ProgramData", "USERPROFILE", "HOME", "TEMP", "TMP",
        "OPSPILOT_PORT",
    ) if name in os.environ}
    env["COMPOSE_PROJECT_NAME"] = "opspilot-demo"
    env["COMPOSE_DISABLE_ENV_FILE"] = "1"
    subprocess.run(
        [sys.executable, str(ROOT / "faults" / "run.py"), operation, scenario],
        cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, check=True, timeout=65,
    )


def public_event(row):
    payload = row["payload"]
    # Saved model history can contain private provider metadata.
    event = {key: value for key, value in payload.items() if key in (
        "step", "text", "usage", "tool", "arguments", "decision", "result", "initial_health",
        "final_health_ok", "recovered_tool", "status", "health_after", "message",
    )}
    return {"seq": row["seq"], **event}


def create_app(store, token: str, *, model_factory=None, fixture=run_fixture, trace_dir=ROOT / "traces"):
    if not token or not re.fullmatch(r"[!-~]+", token):
        raise ValueError("Set OPSPILOT_API_TOKEN to a nonempty bearer token")

    def authorize(authorization: Optional[str] = Header(None)):
        provided = (authorization or "").encode("utf-8")
        if not secrets.compare_digest(provided, ("Bearer " + token).encode("ascii")):
            raise HTTPException(401, "Bearer authentication required", headers={"WWW-Authenticate": "Bearer"})

    app = FastAPI(dependencies=[Depends(authorize)], docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    busy = Lock()
    active_incident = None
    last_scenario = None

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request: Request, _error):
        return JSONResponse({"detail": "Invalid request"}, status_code=422)

    @app.exception_handler(Exception)
    async def operation_failed(_request: Request, _error):
        return JSONResponse({"detail": "The local OpsPilot service could not complete the request"}, status_code=500)

    def run_incident(incident, scenario):
        nonlocal active_incident, last_scenario
        injected = False
        stage = "restore baseline"

        def ask(name, args):
            approval = store.create_approval(incident, name, args, "pending")
            while (decision := store.approval_decision(incident, approval)) == "pending":
                time.sleep(0.4)
            return loop.ApprovedAction(approval) if decision == "approved" else None

        try:
            if last_scenario is not None:
                fixture("reset", last_scenario)
            if not verify.health_check()["ok"]:
                store.record(incident, {"message": "The demo must be healthy before injection"})
                store.set_status(incident, "escalated")
                return
            last_scenario = scenario
            stage = "inject demo fixture"
            fixture("break", scenario)
            injected = True
            stage = "run investigation"
            adapter = model_factory(scenario) if model_factory is not None else None
            loop.main(adapter, approve=ask, trace_dir=trace_dir, store=store, incident_id=incident)
        except Exception as exc:
            print(f"OpsPilot could not {stage} ({type(exc).__name__})", file=sys.stderr, flush=True)
            if not injected and last_scenario == scenario:
                try:
                    fixture("reset", scenario)
                except (OSError, subprocess.SubprocessError) as cleanup:
                    print(f"Demo cleanup failed ({type(cleanup).__name__})", file=sys.stderr, flush=True)
            store.record(incident, {"message": "The demo fixture or investigation did not complete"})
            store.set_status(incident, "escalated")
        finally:
            active_incident = None
            busy.release()

    @app.get("/scenarios")
    def scenarios():
        return [{"id": key, "label": value} for key, value in SCENARIOS.items()]

    @app.get("/incidents")
    def incidents():
        return store.list_incidents()

    @app.post("/incidents", status_code=202)
    def start(body: StartIncident):
        nonlocal active_incident
        if body.scenario not in SCENARIOS:
            raise HTTPException(400, "Unsupported demo scenario")
        if not busy.acquire(blocking=False):
            raise HTTPException(409, "An incident is already in progress")
        try:
            incident = store.create_incident(body.scenario)
            active_incident = incident
            Thread(target=run_incident, args=(incident, body.scenario), daemon=True).start()
        except Exception:
            active_incident = None
            busy.release()
            raise
        return {"id": incident}

    @app.get("/incidents/{incident}/events")
    def events(incident: UUID, after: int = Query(0, ge=0, le=2**63 - 1)):
        current = store.incident(incident)
        if current is None:
            raise HTTPException(404, "Incident not found")
        return {
            "incident": current,
            "events": [public_event(row) for row in store.steps(incident, after)],
            "approvals": store.pending_approvals(incident) if current["status"] == "awaiting_approval" else [],
            "processing": str(incident) == active_incident,
        }

    @app.post("/incidents/{incident}/approvals/{approval}")
    def decide(incident: UUID, approval: UUID, body: DecideApproval):
        if not store.decide_pending(incident, approval, body.decision):
            raise HTTPException(409, "No pending approval for that incident and action")
        return {"decision": body.decision}

    return app


if __name__ == "__main__":
    import uvicorn

    from agent.demo_model import rehearsal_model

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--live", action="store_true", help="Use the configured Gemini model")
    args = parser.parse_args()
    app = create_app(StateStore(), os.environ.get("OPSPILOT_API_TOKEN", ""),
                     model_factory=None if args.live else rehearsal_model)
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, log_level="warning", workers=1)
