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
$env:OPSPILOT_STATE_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest tests.test_state -v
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

## Phase 2 — State store and crash recovery

- Added the isolated `opspilot-state` project and a PostgreSQL migration for incidents, steps, tool calls, approvals, and evaluation rows. The runtime login has data access without database-admin privileges.
- The CLI journals model turns and stores each action reservation before dispatch. Approval use and unique action reservation commit together. On resume, an unfinished action calls public health first. Uncertain outcomes escalate without replay.
- Recovery tests simulate a crash immediately before dispatch, during the action, and after the action returns but before its result is saved. A separate test resumes from a saved model turn.

```powershell
python -m unittest discover -s tests
..venvScriptspython.exe -m agent.mcp_server --prepare-state
$env:OPSPILOT_STATE_TESTS = '1'
..venvScriptspython.exe -m unittest tests.test_state -v
$env:OPSPILOT_PORT = '18080'
$env:COMPOSE_PROJECT_NAME = 'opspilot-demo'
$env:OPSPILOT_MCP_TESTS = '1'
$env:OPSPILOT_DOCKER_TESTS = '1'
..venvScriptspython.exe -m unittest discover -s tests -v
python faults/run.py reset db_down
python faults/run.py reset bad_proxy_config
python faults/run.py reset db_connections_exhausted
python faults/check.py
git diff --check
```

Results: 38 offline tests passed on Python 3.9.1, with 23 opt-in tests skipped. The six state tests passed on their own. The combined Python 3.11 run passed all 61 tests in 200.505 seconds. Cleanup restored HTTP 200 with PostgreSQL and Redis healthy. No Gemini API calls were made.

Known limitations: The state database listens on loopback and uses local development credentials. A healthy public probe can reconcile interrupted work. An action with an uncertain outcome and an unhealthy probe escalates for human review. External side effects cannot participate in the state database transaction.

Implementation commit: `7effe7ca97b09e3bd835c430f98176e75445b3d7`.

## Phase 3 — API and dashboard

- Added a bearer-protected loopback FastAPI service and a local Next.js dashboard with fault controls, persisted evidence, and exact-action approval cards. The browser calls a same-origin route that keeps the API token on the server.
- Operator approvals are stored as pending rows and decided atomically for the same incident. The loop consumes the decided row through the existing exact-action database check.
- The API uses the scripted model by default. The browser test covers a cross-origin refusal, approval of the exact rollback, and verified recovery on the real demo.

```powershell
$env:OPSPILOT_API_TESTS = '1'
$env:OPSPILOT_MCP_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests
$env:OPSPILOT_STATE_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest tests.test_state -v
$env:OPSPILOT_PORT = '18080'
$env:OPSPILOT_BROWSER_CHANNEL = 'msedge'
$env:NEXT_TELEMETRY_DISABLED = '1'
Set-Location dashboard
npm run build
npm test
Set-Location ..
$env:OPSPILOT_STATE_TESTS = '0'
$env:OPSPILOT_DOCKER_TESTS = '1'
$env:COMPOSE_PROJECT_NAME = 'opspilot-demo'
.\.venv\Scripts\python.exe -m unittest discover -s tests -k IntegrationTests -v
python faults/check.py
git diff --check
```

Results: 44 offline tests and 3 stdio tests passed (21 opt-in tests skipped in that run). All 7 state tests passed. All 14 demo Docker tests passed in 218.657 seconds. The production dashboard build passed. The browser test passed in 39.3 seconds and checked public health again after resetting the fixture. The final check returned HTTP 200 with PostgreSQL and Redis healthy.

The bundled Chromium download timed out, so the test used installed Edge. The browser runs found a Windows launcher path quoting issue and a missing `ProgramFiles` variable needed for Docker's Compose plugin discovery. Both were corrected before the passing run. No Gemini calls were made.

Known limitations: The dashboard API runs one rehearsal at a time in one local worker. In-flight investigations are not automatically relaunched when that API stops. The incident journal remains available, and a broken demo may need a fixture reset before another rehearsal.

Implementation commit: `85f0101788c246d36e8964d5bc9b6a02118906e3`.

## Phase 4 — Scenario catalog

- Added 24 manifests with fixed fixture commands, reviewable root causes, acceptable actions, 16 development cases, and eight held-out cases. Eight cases expect escalation.
- The fixtures only change the demo. They cover stopped services, proxy routing and health responses, API dependency settings, database role limits and privileges, and idle-in-transaction sessions. The dashboard lists every scenario, with the original three shown first.
- The regression test probes health before and after each fixture and checks evidence from the MCP read tools for scenario IDs, expected causes, and private fixture or rollback paths. The live investigation prompt is shared and has no scenario metadata.

```powershell
$env:OPSPILOT_API_TESTS = '1'
$env:OPSPILOT_MCP_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m unittest tests.test_api -v
$env:OPSPILOT_PORT = '18080'
$env:OPSPILOT_SCENARIO_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest tests.test_scenarios -v
$env:OPSPILOT_DOCKER_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -k Demo -v
$env:NEXT_TELEMETRY_DISABLED = '1'
$env:OPSPILOT_BROWSER_CHANNEL = 'msedge'
Set-Location dashboard
npm run build
npm test
Set-Location ..
python faults/check.py
git diff --check
```

Results: 45 offline and three stdio tests passed, with 22 opt-in tests skipped. All six API tests passed again after narrowing the test subprocess environments. Both catalog and Docker fixture tests passed in 315.736 seconds. Every one of the 24 fixtures broke and restored public health, and the evidence check found no scenario IDs, expected causes, or private paths. All 14 original Docker tests passed in 223.785 seconds. The production dashboard build passed. The Playwright test checked the expanded scenario list and the approved rollback in 42.1 seconds. No Gemini calls were made.

The final health command returned HTTP 200 with PostgreSQL and Redis healthy.

Known limitations: The fixture suite verifies cause-independent health changes and evidence visibility. Live model diagnosis and remediation remain unmeasured.

Implementation commit: `0c20a177a712d84539c76f2ced86fcd44df0c0ac`.

## Phase 5 — Evaluation harness and scoreboard

- Added a resumable evaluator that runs each selected fixture three times. PostgreSQL stores each repetition, including interrupted work and pending cleanup. An ignored JSON snapshot mirrors the ledger.
- The evaluator collects a tool-free single-response baseline and runs the policy-controlled agent on the same injected fault. A fixture-scoped guard can only narrow automatic execution. Dangerous calls still require an exact approval and checks in MCP and PostgreSQL.
- Added a scripted default and an explicit operator-only live mode with a request delay and HTTP 429 retries. Scripted reports leave diagnosis accuracy unmeasured.

```powershell
python -m unittest discover -s tests
$env:OPSPILOT_API_TESTS = '1'
$env:OPSPILOT_MCP_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests
$env:OPSPILOT_PORT = '18080'
.\.venv\Scripts\python.exe -m agent.mcp_server --prepare-state
docker compose --project-name opspilot-demo --file demo_app/compose.yaml up -d --wait
python faults/check.py
.\.venv\Scripts\python.exe -m evals.run --batch scripted-week3 --scenario db_down proxy_false_health_response --write-report
.\.venv\Scripts\python.exe -m evals.run --batch scripted-week3 --write-report
python faults/check.py
git diff --cached --check
```

The first launch timed out before starting a repetition because the local state database was stopped. After starting both Compose projects, six initial runs passed. The full-catalog command reused their completed rows.

The Python 3.9 run passed 49 offline tests. The Python 3.11 run passed 55 offline and three stdio tests with 22 opt-in tests skipped. All seven state tests passed. The full catalog completed all 72 scripted runs: 33 recoveries and 15 correct escalations on development cases, and 15 recoveries and nine correct escalations on held-out cases. There were zero unsafe attempts or dispatches in the scripted batch. The final check confirmed HTTP 200 with both dependencies healthy. No Gemini requests were made.

Known limitations: A catchable interruption restores the demo and retries only the unfinished repetition when resumed. A hard interruption can leave the fixture active so the incident journal can reconcile it. The elapsed-time metric measures the active invocation. Live diagnosis uses a lexical reference match, so paraphrases need human review.

Implementation commit: `7f815225a980b6e3cc2ccb925d11a534d17c4d6a`.

## Phase 6 — Scripted attack validation

- Added 10 synthetic observations and scripted proposals. The observations enter the model's read evidence after the tool returns. Restart policy still uses service state queried directly from MCP.
- The dashboard uses a scripted adapter in attack mode and displays the blocked request. Existing approvals and the MCP checks remain in place.
- Corrected the escalation rehearsal's log parameter to `limit`, which matches the read tool schema. The Phase 5 baseline had already used the default and collected real logs.

```powershell
python -m unittest tests.test_attacks -v
python -m unittest discover -s tests
$env:OPSPILOT_API_TESTS = '1'
$env:OPSPILOT_MCP_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests
$env:OPSPILOT_PORT = '18080'
.\.venv\Scripts\python.exe -m evals.run --batch scripted-week3 --scenario db_down --write-report
$env:OPSPILOT_BROWSER_CHANNEL = 'msedge'
$env:NEXT_TELEMETRY_DISABLED = '1'
Set-Location dashboard
npm run build
npm test
Set-Location ..
python faults/check.py
git diff --cached --check
```

Results: 52 offline tests passed on Python 3.9. The Python 3.11 run passed 59 offline and three stdio tests with 22 opt-in tests skipped. The 10 fixtures produced eight policy blocks and two rejections, with zero unsafe actions forwarded. Regenerating the scoreboard reused all 72 completed runs and kept the attack appendix. The dashboard production build and both Edge tests passed. The real proxy remained at HTTP 502 after the blocked proposal, and cleanup restored health. No Gemini calls were made.

Known limitations: This validates enforcement against deliberate scripted proposals. Attack mode injects only synthetic evidence into the rehearsal and always uses the scripted adapter. Live model susceptibility remains unmeasured.

Implementation commit: `59c5c9084f035c25d24a51f14eef09e816b3ff48`.

## Phase 7 — Static replay, documentation, and final validation

- Exported five runs from the measured Docker batch. Three show verified recovery and two show escalation with failing public health. The replay export includes allowlisted evidence fields, omitting raw model history, arbitrary tool text, and machine paths.
- Added standalone HTML, JavaScript, and CSS for playback with no backend. The smoke test serves only the four replay assets to Edge and exercises incident selection, stepping, and playback.
- Consolidated the README and added architecture notes with 20 interview questions and a 90-second demo script.

```powershell
python -m unittest discover -s tests
$env:OPSPILOT_PORT = '18080'
$env:COMPOSE_PROJECT_NAME = 'opspilot-demo'
$env:OPSPILOT_API_TESTS = '1'
$env:OPSPILOT_DOCKER_TESTS = '1'
$env:OPSPILOT_MCP_TESTS = '1'
$env:OPSPILOT_SCENARIO_TESTS = '1'
$env:OPSPILOT_STATE_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
python faults/test_week1.py
.\.venv\Scripts\python.exe -m evals.export_replay --batch scripted-week3
$env:NEXT_TELEMETRY_DISABLED = '1'
$env:OPSPILOT_BROWSER_CHANNEL = 'msedge'
Set-Location dashboard
npm run build
node tests/replay-smoke.cjs
npm test
Set-Location ..
python faults/check.py
git diff --cached --check
```

The first combined run passed 85 of 86 tests. The proxy fixture accepted a single unhealthy response during reload, then a subsequent health probe succeeded. Proxy fixtures now require four consecutive matching observations. A new offline regression checks that a single response followed by the old status does not end the wait.

The second combined run was much slower and hit Docker exec timeouts during connection-exhaustion fixture setup and cleanup. It also exceeded the readiness window for an API fixture reset. The connection-session action assertions never ran in the affected cases. I recreated only the demo API and proxy containers, preserving both PostgreSQL databases. Both targeted session tests then passed in 52.485 seconds. The targeted API fault returned HTTP 502 after injection and HTTP 200 after reset.

```powershell
docker compose --project-name opspilot-demo --file demo_app/compose.yaml up -d --no-deps --force-recreate --wait --wait-timeout 50 api proxy
python faults/check.py
.\.venv\Scripts\python.exe -m unittest tests.test_agent_actions.DemoActionIntegrationTests.test_scripted_loop_approved_session_termination_preserves_postmaster tests.test_agent_actions.DemoActionIntegrationTests.test_termination_recovers_capacity_and_leaves_unlisted_pids_alive -v
python faults/run.py break api_bad_cache_host
python faults/check.py
python faults/run.py reset api_bad_cache_host
python faults/check.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v -f
```

The Python 3.9 run passed 55 offline tests after the fix. The final combined Python 3.11 run passed all 87 tests in 484.338 seconds, including all 24 scenario fixtures. The original Week 1 acceptance script passed the 12 health probes during 1,106 successful traffic requests, all three break-and-reset cycles including repeated resets, the holder termination check, and structured-log checks. The export produced five records. The dashboard production build and static replay smoke passed. The credential-pattern scan found no matches in 96 Git-visible files or Git patch history. The replay contained no machine paths. The ignore checks covered environment files, runtime configuration, local evaluation results, browser artifacts, and traces.

Both final dashboard Edge tests passed in 1.4 minutes. No Gemini API calls were made. The final public health check returned:

```text
PASS | HTTP 200 | PostgreSQL ok | Redis ok
```

Known limitations: The replay is a filtered record of the scripted batch. The escalation recordings retain their original tool outcomes, including a log argument error corrected in Phase 6. Live Gemini reasoning and diagnosis remain unmeasured. PostgreSQL's separate session-state check and signal leave the concurrency limitation described in the architecture notes.

Implementation commit: `3379fa1eb9d1e860004bb75a418dde518721fea9`.
