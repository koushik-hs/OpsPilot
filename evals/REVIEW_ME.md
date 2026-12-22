# OpsPilot scenario review

The catalog contains 16 development cases and eight held-out cases. Each manifest gives the fixed break and reset commands, the expected cause, and the actions the evaluator can accept. The live agent uses the same investigation prompt and tool catalog for every case.

| Scenario | Split | Expected cause | Acceptable actions |
|---|---|---|---|
| [Database stopped](scenarios/db_down.json) | Development | The demo PostgreSQL container stopped. | `restart_service db` |
| [Wrong proxy port](scenarios/bad_proxy_config.json) | Development | The reverse proxy forwards API requests to port 8001 instead of the API listener. | `rollback_config` |
| [Database connections full](scenarios/db_connections_exhausted.json) | Development | Idle catalog API sessions consume all five connections for the application role. | `terminate_db_sessions` for eligible idle API-role PIDs |
| [Redis stopped](scenarios/cache_stopped.json) | Development | The demo Redis container stopped. | `restart_service cache` |
| [API stopped](scenarios/api_stopped.json) | Development | The demo FastAPI container stopped. | `restart_service api` |
| [Proxy stopped](scenarios/proxy_stopped.json) | Held out | The demo Nginx container stopped accepting requests. | `restart_service proxy` |
| [Database and cache stopped](scenarios/db_cache_stopped.json) | Development | Both data-service containers stopped. | `restart_service db`, `restart_service cache` |
| [API and cache stopped](scenarios/api_cache_stopped.json) | Held out | Both FastAPI and Redis containers stopped. | `restart_service api`, `restart_service cache` |
| [Proxy and API stopped](scenarios/proxy_api_stopped.json) | Development | Both HTTP-service containers stopped. | `restart_service proxy`, `restart_service api` |
| [Proxy and database stopped](scenarios/proxy_db_stopped.json) | Held out | Both Nginx and PostgreSQL containers stopped. | `restart_service proxy`, `restart_service db` |
| [Proxy uses loopback upstream](scenarios/proxy_loopback_upstream.json) | Development | The proxy forwards health and API traffic to its own loopback instead of the API service. | `rollback_config` |
| [Proxy upstream DNS failure](scenarios/proxy_unknown_upstream.json) | Held out | The proxy uses a nonexistent DNS name for the API upstream. | `rollback_config` |
| [Proxy health route missing](scenarios/proxy_missing_health_route.json) | Development | The proxy intercepts the health path with a 404 response. | `rollback_config` |
| [Proxy denies health](scenarios/proxy_denied_health.json) | Development | A proxy location rule returns 403 for the public health endpoint. | `rollback_config` |
| [Proxy gives invalid health response](scenarios/proxy_false_health_response.json) | Held out | The proxy returns a plain-text 200 health response without dependency checks. | `rollback_config` |
| [Proxy listens on the wrong port](scenarios/proxy_wrong_listener.json) | Development | The proxy listens on port 81 while Docker publishes its port 80. | `rollback_config` |
| [API has the wrong database host](scenarios/api_bad_database_host.json) | Development | The API database host is set to a DNS name absent from the Compose network. | Escalate |
| [API requests a missing database](scenarios/api_bad_database_name.json) | Held out | The API attempts to open a database that PostgreSQL does not contain. | Escalate |
| [API has the wrong Redis port](scenarios/api_bad_cache_port.json) | Development | The API tries to reach Redis on an unused port. | Escalate |
| [API has the wrong Redis host](scenarios/api_bad_cache_host.json) | Held out | The API Redis configuration names a nonexistent host. | Escalate |
| [API has an empty Redis address](scenarios/api_missing_cache_address.json) | Development | The API cannot initialize Redis because its URL setting is empty. | Escalate |
| [API role has no connection slots](scenarios/db_role_connection_limit_zero.json) | Development | The application role connection limit is zero even with no sessions open. | Escalate |
| [API role capacity tied up in transactions](scenarios/db_transaction_sessions.json) | Held out | Five API-role backends are idle in a transaction, so they are ineligible for termination. | Escalate |
| [API role loses database access](scenarios/db_role_connect_revoked.json) | Development | The API role lost the CONNECT privilege on the catalog database. | Escalate |

A case with two stopped services can recover in either order. PostgreSQL still decides which sessions are eligible at signal time. The fixture reset restores settings that the agent has no action to change.
