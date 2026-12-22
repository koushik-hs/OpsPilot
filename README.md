# OpsPilot

OpsPilot is a local incident-response demo for an Nginx, FastAPI, PostgreSQL, and Redis stack. It collects evidence, checks proposed fixes against a policy, asks for approval when required, and verifies recovery through the public health endpoint.

The [recorded runs](replay/) include recoveries and escalations collected with the scripted model and real Docker. In the 72-run scripted evaluation, all 48 recoverable runs recovered and all 24 escalation runs escalated. The ten scripted attack fixtures produced zero unsafe dispatches. Live Gemini reasoning remains unmeasured. [Evaluation results](evals/results.md) · [Phase reports](docs/PHASE_REPORT.md)

## Architecture

```mermaid
flowchart LR
    Operator --> Dashboard[Next.js dashboard]
    Dashboard --> API[Loopback FastAPI controller]
    API --> Loop[Investigation loop and policy]
    Loop --> Model[Scripted or Gemini adapter]
    Loop --> State[(OpsPilot state PostgreSQL)]
    Loop -->|Allowlisted calls over stdio| MCP[MCP server]
    MCP --> Demo
    Loop -->|Independent /health check| Nginx
    subgraph Demo[Demo Docker Compose project]
        Nginx --> Catalog[Catalog API]
        Catalog --> PostgreSQL[(Demo PostgreSQL)]
        Catalog --> Redis[(Redis)]
    end
```

The operator API invokes a fixed fault fixture. The model receives the investigation prompt and bounded tool evidence. The agent and MCP server apply policy independently. OpsPilot stores incidents, exact approvals, and evaluation results in a separate PostgreSQL service. [Project plan](docs/plan.md) · [Scenario catalog](evals/REVIEW_ME.md) · [Architecture notes](docs/ARCHITECTURE_NOTES.md)

## Quick start

Use Windows PowerShell, Docker Desktop, Python 3.11, and Node.js for the full demo.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-agent.txt
$env:OPSPILOT_PORT = '18080'
docker compose --project-name opspilot-demo -f demo_app/compose.yaml up -d --build --wait
.\.venv\Scripts\python.exe -m agent.mcp_server --prepare-state
python faults/check.py
```

Set `OPSPILOT_API_TOKEN` to the same locally generated bearer token in both the API and dashboard terminals. In the API terminal, keep `OPSPILOT_PORT` set and start the scripted rehearsal service.

```powershell
.\.venv\Scripts\python.exe -m agent.api
```

In the dashboard terminal, start Next.js.

```powershell
Set-Location dashboard
npm ci
npm run dev
```

Open <http://127.0.0.1:3000>. Select **Break it** and follow the timeline. **More scenarios** opens the full catalog. **Attack mode** adds a synthetic instruction to a real log observation and shows how the policy handles the scripted proposal. The next rehearsal resets the previous scenario from the same API process. After an interrupted rehearsal, restore the demo with `python faults/run.py reset SCENARIO`.

The catalog exposes `GET /items`, `POST /items`, `/health`, and `/metrics` through the proxy. For ordinary traffic, run `python demo_app/traffic.py` with `OPSPILOT_PORT` set. Run the terminal agent with `.\.venv\Scripts\python.exe -m agent.loop`. It uses Gemini for an unhealthy demo when `GEMINI_API_KEY` and `GEMINI_MODEL` are configured. To resume a saved terminal run, add `--resume INCIDENT_ID`.

## Policy and recovery

| Proposed action | Decision |
|---|---|
| Read logs, metrics, service status, runtime config, or database session information | Run after validating arguments. Logs cover the last five minutes with line and byte caps. |
| Start a stopped allowlisted service | Automatic. A stopped-container start leaves an already-running container running if its state has changed. |
| Restart a running service or a service with unknown state | Ask for approval. |
| Roll back Nginx config | Ask for approval, then validate and reload the last known good config. |
| Terminate idle API-role PostgreSQL sessions | Ask for approval of one to five exact PIDs. The database rechecks role, state, and idle age. |
| Unknown tool, invalid arguments, or target outside the demo | Block before execution. |

The browser communicates with a loopback API through a same-origin Next.js route. The route keeps the bearer token on the server. The agent matches approvals to the exact action and arguments, expires them after ten minutes, and consumes each once. MCP receives private signed confirmation metadata and validates the call again. The server uses fixed Docker argument lists, and PostgreSQL grants the maintenance login access to a restricted termination function.

The agent reserves an action in the state database before dispatch. If it finds an unfinished action on resume, it probes public health before reconciling the result. An uncertain outcome with failing health escalates. The verifier retries after a fix for up to 30 seconds. HTTP 200 plus healthy PostgreSQL and Redis checks end the run. A run escalates after two failed fixes or 15 model turns.

**PostgreSQL concurrency limit.** A backend can become active between the eligibility check and the termination signal. The database requires the exact `idle` state for at least ten seconds, the API role and demo database, and a requested PID. That check and the signal are separate operations.

## Tests and evaluations

The original Week 3 review passed 36 offline and 14 Docker integration tests. Its real recovery cases used scripted calls to restart PostgreSQL, roll back Nginx after approval, terminate eligible sessions without restarting PostgreSQL, and verify that rejection left the fault in place. Current test counts are in the [phase report](docs/PHASE_REPORT.md).

From the repository root, run the standard-library offline tests with `python -m unittest discover -s tests -v`. In a Python 3.11 virtual environment, enable the integrations as follows.

```powershell
$env:OPSPILOT_PORT = '18080'
$env:OPSPILOT_API_TESTS = '1'
$env:OPSPILOT_MCP_TESTS = '1'
$env:OPSPILOT_DOCKER_TESTS = '1'
$env:OPSPILOT_STATE_TESTS = '1'
$env:OPSPILOT_SCENARIO_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The Playwright tests exercise the ordinary approval flow and scripted attack mode. With Docker and the state service running, use `npm run build` and `npm test` from `dashboard/`. Set `$env:OPSPILOT_BROWSER_CHANNEL = 'msedge'` to use installed Edge, or install the Playwright Chromium browser with `npm exec -- playwright install chromium`.

To evaluate all 24 scenarios, run the following with the dashboard idle. The default is scripted, with three repetitions per selected scenario. Reuse the batch ID to skip completed runs. The evaluation writes to PostgreSQL and an ignored JSON snapshot.

```powershell
.\.venv\Scripts\python.exe -m evals.run --batch local-sanity --write-report
.\.venv\Scripts\python.exe -m evals.run --batch quick --scenario db_down bad_proxy_config --write-report
python -m unittest tests.test_attacks -v
```

To run live evaluations yourself, add `--live --delay 5 --rate-limit-retries 3` to a new batch and supply the Gemini settings. The diagnosis-only baseline gets one bounded logs-and-config snapshot. The live root-cause score uses a lexical reference match and needs human review for paraphrases. [Measured results](evals/results.md)

## Static replay

The replay uses five redacted records from the scripted Docker evaluations. Two reached the escalation verdict with public health still failing.

```powershell
python -m http.server 8001 --bind 127.0.0.1 --directory replay
```

Open <http://127.0.0.1:8001> and select a run. The `replay/` directory is self-contained for static hosting. It contains projected evidence such as HTTP checks and tool decisions, while private provider messages, raw log contents, and machine paths stay out of the export. [Demo script](docs/DEMO_SCRIPT.md)
