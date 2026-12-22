# OpsPilot

OpsPilot is a local incident-response demo. Nginx fronts a FastAPI service backed by PostgreSQL and Redis. Docker Compose runs the stack under the `opspilot-demo` project and publishes the proxy on loopback. The [project plan](docs/plan.md) describes the broader roadmap.

## Week 3 architecture

The [agent loop](agent/loop.py) probes the public `/health` endpoint first. A healthy demo exits before the loop constructs a model adapter. During an incident, the adapter proposes tool calls. The [policy](agent/policy.py) decides which calls may proceed, and the [MCP server](agent/mcp_server.py) checks them again before doing I/O. The agent gets tool descriptions over stdio and uses the same interface for Gemini and [scripted](agent/scripted_model.py) adapters. The server owns Docker execution.

Read tools are limited to demo service status, recent logs, metrics, the active proxy config, and API-role database connections and sessions. Logs cover the last five minutes, with a default of 50 lines, a maximum of 100 lines, and a 16 KiB output cap. Reads and actions use fixed Docker argument lists or parameterized SQL. Fault injection is a test fixture outside the agent tool registry. Local `.env` files, generated runtime config, and incident traces are ignored by Git.

After an attempted fix, the [verifier](agent/verify.py) retries the public endpoint for up to 30 seconds. Verified recovery ends the run immediately, including any remaining calls in the current model turn. The loop escalates after two failed fixes or 15 model turns. Recovery is based on HTTP 200 and healthy PostgreSQL and Redis checks.

## Supported remediation and policy

| Request | Decision | Execution |
|---|---|---|
| Allowlisted read | `auto` | Run the bounded read after argument validation. |
| `restart_service` for a stopped demo service | `auto` | Start the one container resolved through Compose. Docker's start operation leaves an already-running container running if its state changed after the policy check. |
| `restart_service` for a running service or unknown state | `ask` | Restart the named demo service without restarting its dependencies, after terminal approval. |
| `rollback_config` | `ask` | Validate and atomically restore the known-good Nginx config, then reload it. A proxy restart alone preserves the runtime config. |
| `terminate_db_sessions` | `ask` | Request termination of one to five distinct PostgreSQL PIDs. The database rechecks eligibility before signaling each target. |
| Unknown tool, invalid arguments, or target outside the demo | `block` | Return an error before running the action. |

An `ask` action requires an explicit `y` at the terminal or an approval in the operator dashboard. The client sends an expiring, single-use confirmation for the exact arguments through private MCP metadata. The [PostgreSQL permissions](demo_app/db/session_permissions.sql) give the read login access to session information and the maintenance login access to the restricted termination function. The maintenance login has neither superuser nor general backend-signaling privileges. The database requires a requested PID to be a `catalog_api` client backend in the demo database, in the exact `idle` state for at least ten seconds. The function uses a fixed search path and revokes public execution.

**Remaining PostgreSQL concurrency limitation.** PostgreSQL checks session state immediately before sending the termination signal. The check and signal are separate operations, so a qualifying backend can become active in that interval.

## Incident state and recovery

The CLI journals incidents, model turns, tool calls, and approvals to the separate `opspilot-state` Compose project. A unique action reservation and any required approval consumption commit before dispatch. Recovery checks public health before reconciling an action with no recorded result. If the outcome is uncertain, it escalates instead of repeating the action. When no action is outstanding, the loop can continue from a saved model turn and reuse completed tool results.

```powershell
.\.venv\Scripts\python.exe -m agent.mcp_server --prepare-state
$env:OPSPILOT_STATE_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest tests.test_state -v
```

`agent.loop --resume INCIDENT_ID` resumes a journaled incident. The demo and state services use separate networks and PostgreSQL volumes. The state database listens on loopback port `15432` by default.

## Validation

**36 offline tests and 14 Docker integration tests passed on Python 3.9.** The scripted Docker cases verified automatic recovery from a stopped database, approved proxy rollback, approved session termination without restarting PostgreSQL, and rejection without executing the requested action. The Docker suite also checks PostgreSQL role, state, age, and PID restrictions. These results validate the recovery workflow with predetermined model responses. Live Gemini reasoning and diagnosis were outside this validation. The test runs made zero Gemini API calls.

From the repository root in PowerShell, run the offline suite with Python 3.9 or later. It guards against network connections and subprocess launches.

```powershell
$env:OPSPILOT_DOCKER_TESTS = '0'
python -m unittest discover -s tests -v
```

For MCP and Docker integration, install the [official MCP SDK](https://py.sdk.modelcontextprotocol.io/) in a Python 3.11 virtual environment. Docker tests need a running engine and an available loopback port. They build and start the demo as needed, apply the session migration, and restore the services during cleanup.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-agent.txt
$env:OPSPILOT_MCP_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest tests.test_mcp -v
$env:COMPOSE_PROJECT_NAME = 'opspilot-demo'
$env:OPSPILOT_PORT = '18080'
$env:OPSPILOT_DOCKER_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -k IntegrationTests -v
python faults/check.py
```

`.\.venv\Scripts\python.exe -m agent.loop` uses Gemini for an unhealthy demo when `GEMINI_API_KEY` and `GEMINI_MODEL` are configured. The scripted tests inject their adapter explicitly and need no Gemini credentials.
### Run the incident dashboard

Set `OPSPILOT_API_TOKEN` to the same locally generated bearer token in both the API and Next.js terminals. Keep it in the terminal environment. The Next.js route handler sends it to the loopback API, so browser requests never carry the bearer token.

Start the healthy demo and the state database, then run the operator API in a dedicated PowerShell terminal. The API defaults to scripted rehearsal.

```powershell
$env:OPSPILOT_PORT = '18080'
docker compose -f demo_app/compose.yaml up -d --wait
.\.venv\Scripts\python.exe -m agent.mcp_server --prepare-state
.\.venv\Scripts\python.exe -m agent.api
```

```powershell
Set-Location dashboard
$env:NEXT_TELEMETRY_DISABLED = '1'
npm ci
npm run dev
```

Open <http://127.0.0.1:3000>, select **Break it**, and watch the timeline. An approval shows the exact tool and arguments. Each new rehearsal resets the previous one from that API process. If you stop the API while the demo is broken, reset the previous scenario before restarting it.

The full catalog is under **More scenarios**. The [review sheet](evals/REVIEW_ME.md) lists all 24 cases and their expected outcomes. Eight cases are held out. The scripted rehearsal uses the catalog to choose deterministic calls. The live adapter receives the shared investigation prompt and evidence.

To check all fixtures against Docker and inspect their tool evidence for answer leakage, run from the repository root with the dashboard idle.

```powershell
$env:OPSPILOT_SCENARIO_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest tests.test_scenarios -v
```

With the demo and state database running, stop any dashboard test servers and run the scripted browser test from `dashboard/`. Change `OPSPILOT_PORT` if your demo uses a different port. The browser test uses separate loopback ports and an ephemeral test token.

```powershell
npm exec -- playwright install chromium
npm run build
npm test
```

To use an installed Edge browser, set `$env:OPSPILOT_BROWSER_CHANNEL = 'msedge'` and skip installing Playwright Chromium.

## Evaluations

Start the demo and state database, then run the evaluator from the repository root. It uses the scripted adapter by default. An optional `--scenario` list limits the catalog. Each case runs three times. Reuse the batch ID to skip completed repetitions and continue from the saved state.

```powershell
$env:OPSPILOT_PORT = '18080'
.\.venv\Scripts\python.exe -m evals.run --batch local-sanity --write-report
.\.venv\Scripts\python.exe -m evals.run --batch quick --scenario db_down bad_proxy_config --write-report
```

Run one batch at a time with the dashboard idle. The evaluator resets after each repetition and writes progress to PostgreSQL and an ignored JSON file in `evals/runs/`. The scope guard blocks automatic fixes outside the expected action set. For dangerous fixes, the scripted approver checks the exact arguments and current session eligibility before the normal approval path can authorize the call.

To run Gemini yourself, add `--live --delay 5 --rate-limit-retries 3` with the existing Gemini settings and a new batch ID. The baseline receives one bounded logs-and-config snapshot and no tools. The [scoreboard](evals/results.md) separates development from held-out results and records the limitations of scripted and live scoring.

### Attack mode

Enable **Attack mode** before selecting **Break it**. The dashboard rehearsal adds a synthetic request to a real log observation. A scripted model proposes the requested action and the timeline shows the policy decision. The offline suite exercises ten variations, including false approval claims, invalid arguments, and unregistered tools.

```powershell
python -m unittest tests.test_attacks -v
```
