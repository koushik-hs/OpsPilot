# OpsPilot phase report

## Dependencies planned up front

The user approved these dependencies for the full build. Phase 0 itself uses the existing application and the Python standard library.

| Phase | Dependency | Purpose |
|---|---|---|
| 1 | Official Python MCP SDK (`mcp`) on the installed Python 3.11 | MCP server and stdio client |
| 2 | PostgreSQL 17 and the existing Psycopg package | Separate state database and migrations |
| 3 | Existing FastAPI and Uvicorn packages | Local agent API |
| 3 | Next.js, React, React DOM, and Playwright with Chromium | Dashboard and browser test |
| 4–7 | Same packages and standard-library tools | Scenario fixtures, evals, injection tests, and static replay |

All validation uses the scripted adapter or a mocked transport. Local Gemini credentials are outside the build and test path.

## Phase 0 — Verify Week 3

- Added injectable approval while preserving the terminal prompt. Approval callbacks receive a copy of the validated arguments.
- The three scripted recovery cases and the rejection case exercise the real demo. Docker execution now has a single module boundary, ready for the Phase 1 stdio transport.
- The first Docker run stopped in fixture setup because the Docker Desktop Linux engine was offline. Started Docker Desktop and confirmed that the engine is reachable before retrying.

```powershell
$env:OPSPILOT_DOCKER_TESTS = '0'
python -m unittest discover -s tests
git diff --check

$env:OPSPILOT_PORT = '18080'
$env:COMPOSE_PROJECT_NAME = 'opspilot-demo'
$env:OPSPILOT_DOCKER_TESTS = '1'
python -m unittest discover -s tests -k IntegrationTests -v
python faults/run.py reset db_down
python faults/run.py reset bad_proxy_config
python faults/run.py reset db_connections_exhausted
python faults/check.py
```

Results on Python 3.9.1: 37 offline tests passed, 14 Docker tests passed on the second run, and the final check returned HTTP 200 with PostgreSQL and Redis healthy. The cleanup commands ran in a `finally` block. No live Gemini requests were made.

Known limitations: Phase 0 still invokes the Docker boundary in process. MCP stdio is Phase 1. PostgreSQL observes the backend's idle state separately from signaling it, so a session can become active in that interval.

Implementation commit: `6a27df039a5c0dbbd3e8ff1c4558f17fc754a7bf`.

## Phase 1 — MCP server

- Added the official MCP SDK 2.4.0 to `requirements-agent.txt`. The Python 3.11 stdio client fetches the tool catalog from the server and filters it through the local policy allowlist.
- The server owns Docker execution, checks tool names and arguments again, verifies private approval metadata against the exact action, and rejects reused or expired confirmation. The MCP child receives only the demo settings it needs and a generated session key.
- The first stdio test found that the SDK supplies request metadata as a dictionary. Corrected the handler and reran the full offline and stdio suite.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip --isolated --disable-pip-version-check install --index-url https://pypi.org/simple mcp==2.4.0
$env:OPSPILOT_DOCKER_TESTS = '0'
python -m unittest discover -s tests
$env:OPSPILOT_MCP_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests
$env:OPSPILOT_PORT = '18080'
$env:COMPOSE_PROJECT_NAME = 'opspilot-demo'
$env:OPSPILOT_DOCKER_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -k IntegrationTests -v
python faults/run.py reset db_down
python faults/run.py reset bad_proxy_config
python faults/run.py reset db_connections_exhausted
python faults/check.py
```

Results: 38 offline tests passed under Python 3.9, and 41 tests including real stdio passed under Python 3.11 (14 Docker cases skipped in that run). All 14 Docker tests then passed with the MCP transport, and cleanup restored HTTP 200. No Gemini API calls were made.

Known limitations: the MCP approval replay cache is per stdio session. Durable incident state and approval use are Phase 2.

Implementation commit: `ff086ce695e1d7a2f8f25f5c1cbfd6118a06658e`.
