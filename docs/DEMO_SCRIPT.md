# 90-second demo script

Start the healthy demo, state database, operator API, and dashboard beforehand. Open the dashboard and keep the static replay or scoreboard available in a second tab.

| Time | On screen | Say |
|---|---|---|
| 0–12 s | Show the OpsPilot console and the healthy catalog. | “OpsPilot investigates a local catalog app. This walkthrough uses a scripted model and real Docker. I can reproduce the workflow without using Gemini quota.” |
| 12–36 s | Select **Break it** for **Database stopped**. Expand the status evidence once it appears. | “The public check failed, then the agent queried service status. A stopped allowlisted service can be started automatically. The final HTTP 200 comes from a separate health probe.” |
| 36–67 s | Select **Break it** for **Wrong proxy port**. Show the expected rollback tool and `{}` arguments, then click **Approve**. | “This proposes a config change, so the exact action needs approval. The agent journals its execution and verifies the public route after Nginx reloads.” |
| 67–82 s | Show the replay or evaluation results. | “The scripted evaluation ran 72 times. It verified 48 recoveries and 24 correct escalations. Ten defensive fixtures exercised policy and approval blocks.” |
| 82–90 s | Point to one escalated replay or the architecture notes. | “Uncertain operations escalate. Live Gemini diagnosis still needs its own evaluation.” |

If a service is still starting, show its recorded replay while the live health probe completes.
