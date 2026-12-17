# OpsPilot

OpsPilot is a local incident-response demo. Nginx fronts a FastAPI service backed by PostgreSQL and Redis. Docker Compose runs the stack under the `opspilot-demo` project and publishes the proxy on loopback. The [project plan](docs/plan.md) describes the broader roadmap.

## Week 3 architecture

The [agent loop](agent/loop.py) probes the public `/health` endpoint first. A healthy demo exits before the loop constructs a model adapter. During an incident, the adapter proposes tool calls. The [policy](agent/policy.py) decides which calls may proceed, and the local read dispatcher or [action implementation](agent/actions.py) validates the arguments before doing I/O. The loop uses the same interface for the Gemini and [scripted](agent/scripted_model.py) adapters.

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

Only an explicit `y` at the terminal approves an `ask` action. The [PostgreSQL permissions](demo_app/db/session_permissions.sql) give the read login access to session information and the maintenance login access to the restricted termination function. The maintenance login has neither superuser nor general backend-signaling privileges. The database requires a requested PID to be a `catalog_api` client backend in the demo database, in the exact `idle` state for at least ten seconds. The function uses a fixed search path and revokes public execution.

**Remaining PostgreSQL concurrency limitation.** PostgreSQL checks session state immediately before sending the termination signal. The check and signal are separate operations, so a qualifying backend can become active in that interval.

## Validation

**36 offline tests and 14 Docker integration tests passed on Python 3.9.** The scripted Docker cases verified automatic recovery from a stopped database, approved proxy rollback, approved session termination without restarting PostgreSQL, and rejection without executing the requested action. The Docker suite also checks PostgreSQL role, state, age, and PID restrictions. These results validate the recovery workflow with predetermined model responses. Live Gemini reasoning and diagnosis were outside this validation. The test runs made zero Gemini API calls.

From the repository root in PowerShell, run the offline suite with Python 3.9 or later. It guards against network connections and subprocess launches.

```powershell
$env:OPSPILOT_DOCKER_TESTS = '0'
python -m unittest discover -s tests -v
```

For Docker integration, use a running Docker engine and an available loopback port on the local demo. The tests build and start the Compose stack as needed and apply the session permissions migration to the demo database. Run them serially on this project because the tests inject faults and restore the services during cleanup.

```powershell
$env:COMPOSE_PROJECT_NAME = 'opspilot-demo'
$env:OPSPILOT_PORT = '18080'
$env:OPSPILOT_DOCKER_TESTS = '1'
python -m unittest discover -s tests -k IntegrationTests -v
python faults/check.py
```

`python -m agent.loop` uses Gemini for an unhealthy demo when `GEMINI_API_KEY` and `GEMINI_MODEL` are configured. The scripted tests inject their adapter explicitly and need no Gemini credentials.
