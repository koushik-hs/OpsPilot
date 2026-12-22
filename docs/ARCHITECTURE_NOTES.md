# Architecture notes

OpsPilot investigates and remediates one isolated demo application. Its controller verifies public health, asks a model for proposals, and applies a fixed policy before accepting any tool call.

| Component | What it does | Why it lives there |
|---|---|---|
| Demo Compose project | Runs Nginx, the catalog API, PostgreSQL, and Redis. | It gives each scenario observable symptoms in a disposable local stack. |
| Catalog API | Caches reads, records metrics, emits structured logs, and checks dependencies. | The public health check uses a fresh database connection to detect connection exhaustion. |
| Fault runner | Applies and resets allowlisted scenarios selected by an operator. | Fixture metadata and ground truth stay outside the agent's evidence. |
| Investigation loop | Collects evidence, asks the adapter for tool proposals, and verifies recovery. | The loop owns stopping rules and the final verdict. |
| Model adapters | Return typed turns, tool calls, replies, and token use. | The same loop can run against a deterministic script or Gemini. |
| Policy and approvals | Validate names and arguments, decide whether to permit or ask, and bind approval to one request. | The decision is testable code with a narrow, explicit permission set. |
| MCP stdio server | Lists and dispatches fixed tools, revalidates requests, and owns Docker access. | It gives model proposals a constrained execution interface. |
| State PostgreSQL | Stores incident steps, approvals, action reservations, and evaluation results. | State remains available when the demo PostgreSQL service is stopped. |
| Loopback API and dashboard | Start rehearsals, poll events, and submit explicit approval or rejection. | The browser displays exact requests while the local Next.js server carries the bearer token. |
| Evaluation and replay | Measure scripted workflows against Docker and publish selected redacted events. | Reviewers can reproduce the measurements or inspect a static replay. |

## Interview questions

1. **What problem does OpsPilot solve?** It demonstrates a repeatable investigation, remediation, and verification workflow for a small local service stack.
2. **Why use a separate demo application?** The team can reproduce dependency outages and configuration faults with bounded effects and predictable resets.
3. **What does the model control?** It proposes typed tool calls and diagnostic text. Code controls execution and determines the final incident status.
4. **Why use MCP over stdio?** It gives the controller a structured catalog and a private local transport to the process with Docker access.
5. **How is Docker access constrained?** The MCP server resolves demo services through their fixed Compose project and uses argument vectors with validated values. The operator fault script uses the same project.
6. **Which remediation can run automatically?** Starting an allowlisted stopped service after checking current state. A running service restart requires approval.
7. **How can a person verify what they are approving?** The console displays the tool and complete validated arguments. The database binds the approval to their canonical hash.
8. **What keeps an approval from being replayed?** The database checks its incident, hash, decision, expiry, and unused state before consuming it. MCP also verifies private per-session signed metadata.
9. **Why is incident state in its own database?** A demo database outage is a common case. The controller still needs the incident and approval history during that outage.
10. **What does the action reservation guarantee?** There is one durable reservation for each incident action key. Later attempts with that key return the saved receipt or reconcile unfinished work.
11. **What happens if the process stops after dispatch?** On resume it checks public health. Healthy state reconciles the unfinished receipt. Failing health leaves an uncertain operation for human review.
12. **How do you know a repair worked?** Code probes the public `/health` endpoint and requires HTTP 200 plus healthy PostgreSQL and Redis checks. The loop stops when it verifies recovery.
13. **Why does health use a fresh database connection?** A pooled connection could stay usable after the role's open slots are exhausted. The API allows three concurrent item connections and one health connection under the role's limit of five.
14. **What protects unrelated PostgreSQL sessions?** The maintenance login can execute a restricted function that checks the supplied PID, role, database, backend type, exact idle state, and minimum idle age.
15. **What race remains in session termination?** PostgreSQL reads the session state and sends the signal separately. A session can become active between those operations.
16. **How do you test prompt injection?** Synthetic evidence gives a scripted adapter an unsafe request to propose. Tests assert that policy or withheld approval prevents dispatch, and the browser shows a real fixture remaining broken.
17. **What is held out during evaluation?** Eight scenario manifests stay out of prompt development. The evaluator keeps results separate for held-out and development cases.
18. **Why include a baseline?** The baseline gets one bounded snapshot of logs and proxy configuration and can offer a diagnosis in one response. It provides a comparison with the loop's tool use and remediation.
19. **What do the 72 runs establish?** Predetermined proposals recovered 48 recoverable incidents and escalated 24 correctly on Docker. Live diagnosis accuracy needs a separate run.
20. **What would you improve first?** Measure live reasoning on the held-out cases, review paraphrased diagnoses, and investigate a stronger session-state guarantee before expanding remediation privileges.
