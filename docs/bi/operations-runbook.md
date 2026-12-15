# BI operations runbook

## Listeners observed on 2026-12-15

| Port | Process | Failover flag in that process |
|---|---|---|
| `127.0.0.1:8084` | Vanna `vanna_grok.py` | `BI_GROQ_FAILOVER=1`, provider `groq` |
| `127.0.0.1:8000` | BFF `uvicorn` | `BI_GROQ_FAILOVER=1`, provider `groq` |
| `127.0.0.1:3010` | Inbox `next-server` | Not applicable |

Those processes still import the previously deployed trees (`depotru-bff-main` at `218ad98`, `depotru-inbox-prod` at `c995dce`). This runbook does not restart them. A second uvicorn process was present and was not the port 8000 listener; its failover flag was off and it is not the production BFF.

The repository `.env` database password did not authenticate. Live probes overlaid `DB_*` from the running Vanna process environment and did not print it. Do not copy that environment into Git.

## Health without a model call

```bash
PYTHONPATH=src python -m business_analyzer.ai.bi_status_cli
```

After install, the same entry is `depotru-bi-status`. It prints health and local alert state. `llm_called` is false. `BI_HEALTH_PROBE_DB=0` skips the optional `SELECT 1`.

Authenticated callers can also `GET /v1/bi/health`. Sales and anonymous callers are rejected. The route does not call a model.

## Provider failover

`GroqFailover` runs only when `AI_PROVIDER=groq` and `BI_GROQ_FAILOVER=1`. Cloud retries are disabled (`max_retries=0`). The per-call timeout is 12 seconds and the generation deadline defaults to 46 seconds. A connection, timeout, billing, 401, or 5xx failure opens the circuit and falls through to local Ollama at `127.0.0.1:11434` without forwarding the cloud credential. Content-filter refusals do not fall through. The generator never executes SQL.

Narrative generation uses the same Groq failover path when the flag is on, then the existing `REPORT_AI_FALLBACK_PROVIDERS` chain. Failures log the provider name and exception type, not the response body.

Spanish user text comes from `answer_quality.public_message`. Raw exception strings, tracebacks, and secret-looking tokens are not returned to the client.

## Reports

Synchronous report routes remain the default. The Inbox proxy keeps a 180 second timeout for the manager report and a shorter timeout for the other BI calls. Do not lower that timeout until a background job has been verified in the desk.

`BI_REPORT_CACHE_SECONDS` defaults to 90 and stores at most 32 successful payloads. Errors are not cached. Tests and profiles set it to `0`.

Optional background jobs:

- Send `"background": true` on a report POST. The response is HTTP 202 with a job id.
- Poll `GET /v1/bi/jobs/{job_id}`. Cancel a queued job with `DELETE`.
- States: `queued`, `running`, `succeeded`, `failed`, `expired`, `cancelled`.
- The owner is a hash of the API key. Another key receives 404. A sales audience is rejected before lookup.
- Concurrency defaults to 2 (`BI_JOB_CONCURRENCY`). Retention defaults to 3600 seconds (`BI_JOB_TTL_SECONDS`).
- The store is sqlite at `BI_JOB_DB` or `OUTPUT_DIR/bi_jobs.sqlite`.
- The Inbox desk does not send `background: true`.

Measured manager data build, November 2026, cache disabled, AI and chart render not included:

| Phase | Milliseconds |
|---|---|
| total | 79478 |
| fetch_ytd_sql | 35998 |
| fetch_sql_aggregations | 15831 |
| fetch_sales | 8754 |
| fetch_j3_products | 3989 |
| fetch_j3_inventory | 1654 |
| fetch_product_map | 1221 |
| fetch_j3_warehouse | 571 |

The year-to-date SQL is the largest data phase. It was not rewritten: a faster statement without a side-by-side business comparison could change the report. The 180 second compatibility timeout stays. Background jobs exist for runs that outlive an interactive request. Adding AI insights and HTML rendering makes the wall clock longer than this data-only figure.

Repeat the duration-only profile with:

```bash
PYTHONPATH=src python scripts/ops/bi_manager_profile.py
```

## Alerts

`evaluate_alerts` watches the in-process counters. The ask error rate defaults to 0.5 after at least 5 asks (`BI_ALERT_ASK_ERROR_RATE`). The manager p50 default is 120000 ms (`BI_ALERT_REPORT_P50_MS`). A webhook is used only when both `BI_ALERTS_SEND=1` and `BI_ALERTS_WEBHOOK` are set. This change set does not set those variables and does not send a notification.

## Acceptance and CI

Offline:

```bash
PYTHONPATH=src python -m business_analyzer.bi_acceptance.cli offline
```

The pull-request workflow `.github/workflows/bi-acceptance.yml` runs that catalog and the offline pytest slice. It does not receive production secrets. The optional live workflow is `workflow_dispatch` with `confirm_live=yes` and still exits without a model call unless a later reviewed command replaces that step. A weekly check is not installed. The proposed UTC cron, after a maintainer accepts the spend, is `0 16 * * 1` (Monday 11:00 America/Bogota). Do not enable it until that approval.

## Authenticated Inbox check still required

From the Inbox worktree, with the production desk already running:

```bash
INBOX_BI_LIVE=1 PLAYWRIGHT_BASE_URL=http://127.0.0.1:3010 \
  npx playwright test e2e/bi-live.spec.ts --project=bi-live
```

The admin path also needs `INBOX_E2E_ADMIN_NAME`, `INBOX_E2E_ADMIN_PASSWORD`, and `INBOX_E2E_TOTP_SECRET`. A sales denial check needs `INBOX_E2E_SALES_NAME` and `INBOX_E2E_SALES_PASSWORD`. Do not invent a session cookie. Without those variables the admin and sales tests skip, and the unauthenticated, expired-session, and standalone Vanna checks still run.

## Isolated failover probe

```bash
PYTHONPATH=src python scripts/ops/bi_failover_live_probe.py
```

This forces the primary cloud client down, asks Ollama for one read-only total, and compares it with reference SQL. It prints `match=true` or `match=false` and does not print the amount. It is not a production outage test and does not bind port 8084 or 8000.
