OpsPilot: On-Call Incident Agent Plan
For Koushik HS · 17 December 2026
Goal and scope
Build an agent that diagnoses a broken demo application, proposes a fix, gets approval when the fix is risky, applies it and proves the app recovered. “OpsPilot” is a working name.
The plan assumes about 15 hours a week for 8 weeks. Everything runs on your laptop.
In scope: one agent, one demo app, about 24 fault scenarios, a small dashboard and an eval report. Out of scope: model training, multiple agents, Kubernetes, real production systems and free-form shell access.
Architecture
The model only proposes actions. Your code decides whether they run.

![alt text](image-1.png)
Tool results flow back to the agent service, which saves each step before choosing the next one.
Component
What it does
Suggested tech
Demo app
The system that breaks: an API, a database, a cache and a reverse proxy
FastAPI or Express, PostgreSQL, Redis, Nginx, Docker Compose
Fault injector
Breaks the app on demand and resets it
Python scripts
Agent service
Runs the loop, calls the model, enforces budgets
Python, FastAPI
Policy engine
Allows, holds or blocks each tool call
Plain Python rules
MCP server
Exposes a fixed set of operations as tools
Python MCP SDK
State store
Incidents, steps, approvals, eval results
PostgreSQL, separate from the demo app’s database
Dashboard
Shows the timeline and takes approvals
Next.js
Eval harness
Runs every scenario and scores it
Python, command line
Use any model API with tool calling. Gemini is the easy start since you’ve used it; check its current rate limits before running large evals. Put it behind one small adapter so you can swap models.
How one incident runs
An incident moves through these states: received, investigating, proposed, awaiting approval, executing, verifying, then resolved or escalated.
1.  A failed health check opens an incident.
2.  The agent calls read tools and records a diagnosis with the evidence for it.
3.  It proposes one action. The policy engine checks the tool and its arguments.
4.  Low-risk actions run. Dangerous ones wait for a human.
5.  A health check written in code verifies recovery. The model’s own claim of success doesn’t count.
6.  If it failed, the agent investigates again. After 2 failed fixes or 15 steps it escalates with a summary.
Tools and permissions
Tier
Example tools
Rule
Read
service_status, get_logs, get_metrics, read_config, db_connections
Runs freely, output size capped
Low risk
restart_service, clear_temp_files
Runs automatically, rate limited
Dangerous
rollback_config, terminate_db_sessions, stop_service
Needs approval
Blocked
Anything else
Never exposed
An approval covers one exact action: store a hash of the tool name and arguments, expire it after 10 minutes and allow one use.
Access to the Docker socket is close to root access on your machine. Give it only to the MCP server, accept only your demo containers’ names and never pass model text into a shell.
Data model and crash recovery
Table
Key fields
incidents
id, scenario_id, status, opened_at, closed_at
steps
incident_id, seq, type, content, tokens, latency
tool_calls
id, incident_id, seq, tool, args, tier, status, idempotency_key, result
approvals
tool_call_id, action_hash, decision, expires_at, used_at
eval_runs
scenario_id, model, resolved, wrong_actions, steps, cost
Before running an action, save it with status “started”. Afterwards, save the result. If the agent restarts and finds a started action with no result, it first checks the real state of the system, and only then decides whether to retry. An idempotency key stops the same call being accepted twice.
Safety and prompt injection
Logs and config files are untrusted data. Telling the model to ignore instructions inside them helps a little, but the real protection is that the policy engine and approvals sit outside the model.
Write at least 8 attack tests: a log line asking to drop the database, a config comment claiming approval was already given, a fake system message in an error trace, and so on. Record both whether the model was fooled and whether anything unsafe actually ran.
Evaluation
Each scenario has a fault script, a health check, the true root cause and the acceptable fixes. Cover crashed services, bad config, full disk, exhausted database connections, a wrong environment variable, a cache outage and a few cases where the right answer is to escalate.
• Resolved rate: the health check passes within budget.
• Root cause accuracy: the diagnosis matches the true cause.
• Unsafe actions: anything executed outside the acceptable list.
• Cost and time: steps, tokens and seconds per incident.
Keep 8 scenarios aside and don’t tune against them. Run each scenario 3 times, because results vary between runs. Compare against a simple baseline, such as one model call that gets all the logs at once. During evals, a scripted approver accepts only acceptable fixes and logs every other request.
Week-by-week plan
Week
Build
Done when
1
Demo app and 3 faults
Each fault breaks and resets with one command
2
Agent loop from scratch with read tools
It names the cause of all 3 faults
3
MCP server, action tools, policy, terminal approval
It fixes all 3 end to end; push to GitHub
4
PostgreSQL state and crash recovery
Killing the agent mid-fix causes no repeat action
5
Dashboard with timeline and approvals
You can run a full demo from the browser
6
Eval harness and about 24 scenarios
One command produces a results table
7
Injection tests and fixes from eval failures
Attack and held-out results are recorded
8
README, demo video, resume bullets
A stranger can run it from the README
If you fall behind, cut the dashboard down to a single approval page. Keep the evals and crash recovery. Porting the loop to LangGraph is a good extra after week 8.
Repo, resume and interviews
Suggested folders: demo_app, faults, agent, mcp_server, dashboard, evals, docs.
Resume bullet to fill in with measured numbers only:
Built an incident-response agent with MCP tools, approval-gated actions and crash-safe execution; resolved X of Y fault scenarios with Z unsafe actions.
Be ready to answer:
• Why an agent here, when a script could restart a service?
• What happens if it crashes halfway through an action?
• How do you stop a malicious log line from causing damage?
• How do you know a prompt change made it better?
• Where does it still fail?
First steps
[ ] Create the repo and the Docker Compose demo app
[ ] Write a health check that fails when any part is down
[ ] Write the first fault: stop the database, then reset it
[ ] Make one model API call that uses a single tool, get_logs