# Final acceptance report

Date: 2026-12-16. This report covers the hardening worktrees, not a production deploy. Nothing in this change set was merged or restarted onto the live listeners.

Pull requests, open for review and not merged:

- Database: https://github.com/Trujillofa/depotru_database/pull/157 (`feat/bi-harden-platform`)
- Inbox: https://github.com/Trujillofa/depotru-inbox/pull/146 (`feat/bi-harden-e2e`)

Inbox review-fix commit: `b89f597f57f31d6dd7a8a8db080f67dda0dfa292`. Codex requested changes on database `4136782` and inbox `fcc5bec`. The database review-fix SHA is the commit that contains this report's code; the summary file records it once that commit exists.

## Result

The six review blockers are fixed in code and in offline tests. Production `ask_nl` no longer reads the acceptance catalog. Checkpoints resume only compatible successes. Report jobs stay disabled until `BI_JOBS_ENABLED=1`, and ownership is a server-signed actor rather than the shared API key. Acceptance surfaces are named separately. The CI-safe suite is green.

The authenticated Inbox desk was not run. The full 100-question live sample was not run. One single-shot failover request fell through to the local model, and that SQL was rejected before execution.

## Codex blockers

| Blocker | Resolution |
|---|---|
| P0-01 benchmark contamination | `ask_nl` uses `ai.capability` and the metric dictionary. It does not import `bi_acceptance`. Dictionary comparisons and the internal exclusion probe no longer pass a question. Judgments split supported, unsupported, ambiguous, unavailable, failed, and unexecuted. `live_accuracy` on the offline report is null. |
| P0-02 checkpoint resume | Receipt identity is surface, question id, dataset fingerprint, code revision, reference version, and reporting cutoff `2026-11-30`. Only a compatible success is skipped. Failures stay. Writes use a temporary file and `os.replace`. A corrupt file is renamed and not trusted. |
| P0-03 authenticated E2E | `e2e/bi-acceptance-assertions.ts` requires HTTP 200, rejects an error payload, downloads the file when required, and checks period text. An empty invoice is not a success. Missing credentials raise `ACCEPTANCE_INCOMPLETE`. Offline Playwright proves a simulated HTTP 200 error fails those assertions. |
| P0-04 job ownership | `BI_ACTOR_SECRET` HMAC. Unsigned identity headers are ignored. The API key is not hashed. Status, cancel, result, download, and expiry use the actor. Two users sharing `bikey` cannot read each other's job or file. Background routes return 403 unless `BI_JOBS_ENABLED=1`. |
| P0-05 surfaces | Adapters are `engine`, `vanna_http`, `bff_http`, and `inbox_http`. `full` prints the surfaces it was asked to exercise. Reference SQL and the failover probe use `execute_readonly_query`. An unconfigured HTTP surface is `unexecuted`. |
| P0-06 CI | The unused `exc` binding in `run_kpi_board` is gone. The API-key SHA-256 owner is gone. The CI-safe suite below passed. |

## Evidence

| Check | Result |
|---|---|
| `pytest tests/ -m "not requires_db and not requires_api"` | 2077 passed, 4 skipped, 36 deselected, 102.45s |
| Failover `tests/ai/test_bi_failover.py` | 15 passed, including the deadline cap |
| Failover hardening | 9 passed |
| Jobs and health | 7 passed, including two actors and restart expiry |
| Acceptance adversarial, checkpoint, offline | 6 + 5 + 3 passed |
| Answer quality, dictionary, BI routes, invoice grain | 4 + 5 + 31 + 7 passed |
| `bi_acceptance.cli offline` | ok, 100 questions, 0 errors, `live_accuracy` null |
| mypy on the touched BI modules, `--follow-imports=skip` | no issues in 12 files |
| flake8 E9, F63, F7, F82, F841 on the touched modules | 0 |
| Inbox vitest `bi-proxy`, `bi-answer`, `screen-access`, `bff-bi` | 26 passed |
| Playwright `e2e/bi-acceptance-offline.spec.ts` | 2 passed |
| Single-shot failover probe, 2026-12-16 | `probe=rejected reason=unsafe_sql sql_executed=false match=false` |
| Manager data profile, November 2026, measured 2026-12-15 | `total_ms=79478`, largest phase `fetch_ytd_sql=35998` |
| `banco_datos.Fecha` | `date` |

The four skipped tests are in `tests/test_formatting.py` and are pre-existing skips, not acceptance skips. Commands used the database worktree with `PYTHONPATH=src` and the repository virtualenv. Inbox tests used the production `node_modules` via a local symlink that is not committed.

## Not executed

- Admin login, TOTP, the six report desk run, invoice download, and the sales-session denial. Running `e2e/bi-live.spec.ts` without the credential variables now fails with `ACCEPTANCE_INCOMPLETE` instead of skipping.
- Standalone Vanna `generate_sql` plus `run_sql` for a real business question. That step is in the live spec and was not run.
- `vanna_http`, `bff_http`, and `inbox_http` acceptance samples. They are separate adapters and were not treated as exercised.
- Full live acceptance (`full --confirm-live --surface all`).
- A second failover model or a Groq retry. The single rejected SQL was not retried.
- Manager report with AI narrative and HTML/PDF render.
- Production restart or deploy.

## Remaining human step

On the Inbox worktree, with credentials supplied out of band:

```bash
INBOX_BI_LIVE=1 PLAYWRIGHT_BASE_URL=http://127.0.0.1:3010 \
INBOX_E2E_ADMIN_NAME=... INBOX_E2E_ADMIN_PASSWORD=... \
INBOX_E2E_TOTP_SECRET=... INBOX_E2E_INVOICE=... \
INBOX_E2E_SALES_NAME=... INBOX_E2E_SALES_PASSWORD=... \
npx playwright test e2e/bi-live.spec.ts --project=bi-live
```

Do not print those values and do not create a session by hand.

## Production notes for the reviewer

- Live Vanna and BFF already have `BI_GROQ_FAILOVER=1`. They still run commit `218ad98` from `depotru-bff-main`. This branch is not deployed.
- Inbox production is commit `c995dce` in `depotru-inbox-prod`.
- The repository `.env` database login is stale. The probe overlaid the running service environment and did not record it.
- Background jobs remain off. The Inbox desk remains synchronous with the 180 second manager timeout.
- YTD SQL was not rewritten.
- Alerts do not send.
- No customer identifiers or financial amounts are in this report.
