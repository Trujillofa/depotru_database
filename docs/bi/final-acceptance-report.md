# Final acceptance report

Date: 2026-12-15. This report covers the hardening worktree, not a production deploy. Nothing in this change set was merged or restarted onto the live listeners.

Pull requests, open for review and not merged:

- Database: https://github.com/Trujillofa/depotru_database/pull/157 (`12d17c80af78207f2fe21bd97527ea920a20399e` on `feat/bi-harden-platform`)
- Inbox: https://github.com/Trujillofa/depotru-inbox/pull/146 (`fcc5beceb9f475fa0afeafb3f4c006fd27b6625d` on `feat/bi-harden-e2e`)

## Result

Offline hardening is implemented and tested. One isolated live failover comparison matched an independent November 2026 total. One manager data profile measured 79.5 seconds before AI or HTML. Authenticated Inbox report execution is blocked on real admin credentials. The full 100-question live sample was not run.

## Evidence

| Check | Result |
|---|---|
| Failover unit tests `tests/ai/test_bi_failover.py` | 14 passed |
| Failover hardening `tests/ai/test_bi_failover_hardening.py` | 9 passed |
| Answer quality `tests/ai/test_answer_quality.py` | 4 passed |
| Metric dictionary `tests/analysis/test_metric_dictionary.py` | 5 passed |
| Acceptance offline `tests/bi/test_acceptance_offline.py` | 3 passed |
| Jobs and health `tests/ai/test_bi_jobs_health.py` | 5 passed |
| BI routes `tests/platform/test_bi_api_routes.py` | 31 passed |
| Invoice grain `tests/ai/test_invoice_grain.py` | 7 passed |
| `bi_acceptance.cli offline` | ok, 100 questions, 0 errors |
| Inbox vitest `bi-answer`, `bi-proxy`, `screen-access` | 22 passed |
| Playwright `bi-live` without credentials | 3 passed, 2 skipped |
| Isolated failover probe | `match=true`, provider `ollama`, primary unavailable, SQL executed, amount not printed |
| Manager data profile, November 2026 | `total_ms=79478`, largest phase `fetch_ytd_sql=35998` |
| `banco_datos.Fecha` | `date` |

Commands used the database worktree with `PYTHONPATH=src` and the repository virtualenv. Inbox tests used the production `node_modules` via a local symlink that is not committed.

## Not executed

- Admin login, TOTP, six-report desk run, and manager download in the browser.
- Sales-user browser denial. The BFF sales audience was already observed returning 403 on `/v1/bi`.
- Full live acceptance (`full --confirm-live`) for Vanna and Inbox.
- Manager report with AI narrative and HTML/PDF render.
- GitHub Actions run of `.github/workflows/bi-acceptance.yml` until the pull request opens.
- Production restart or deploy.

## Remaining human step

On the Inbox worktree:

```bash
INBOX_BI_LIVE=1 PLAYWRIGHT_BASE_URL=http://127.0.0.1:3010 \
INBOX_E2E_ADMIN_NAME=... INBOX_E2E_ADMIN_PASSWORD=... INBOX_E2E_TOTP_SECRET=... \
npx playwright test e2e/bi-live.spec.ts --project=bi-live
```

Add `INBOX_E2E_SALES_NAME` and `INBOX_E2E_SALES_PASSWORD` for the sales denial. Do not print those values and do not create a session by hand.

## Production notes for the reviewer

- Live Vanna and BFF already have `BI_GROQ_FAILOVER=1`. They still run commit `218ad98` from `depotru-bff-main`.
- Inbox production is commit `c995dce` in `depotru-inbox-prod`.
- The repository `.env` database login failed. Probes used the running service environment and did not record it.
- Background jobs are opt-in. The Inbox desk remains synchronous with the 180 second manager timeout.
- YTD SQL was not rewritten.
- Alerts do not send.
- No customer identifiers or financial amounts are in this report.
