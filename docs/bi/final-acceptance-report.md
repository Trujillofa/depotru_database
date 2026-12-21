# Final acceptance report

Date: 2026-12-17. This report covers the hardening worktrees, not a production deploy. Nothing in this change set was merged or restarted onto the live listeners.

Pull requests, open for review and not merged:

- Database: https://github.com/Trujillofa/depotru_database/pull/157 (`feat/bi-harden-platform`)
- Inbox: https://github.com/Trujillofa/depotru-inbox/pull/146 (`feat/bi-harden-e2e`)

Second-review implementation: database `086126f65e77249f9877c632647c193efe995a9a`, then `d6fbdf097009f3181dc4a3fd5ae05556060c1481` and `310d9ab8a01f43b7bd4ad490bcbb8d5722776353`, including the merge of main `2d4ba5bb67d5cf30a354601f298b2d8a76d42609`. Inbox `3c501dcdf03fb0a0316873cebd1f932b120e78cc` includes the merge of master. Codex had requested changes on database `fad49056128722ed14d7b44e54ec1da5a66bf7a3` and inbox `b89f597f57f31d6dd7a8a8db080f67dda0dfa292`.

Third-review implementation, after Codex requested changes on database `c1f18ed557984ae49e824eef93a99b53a75968ef` and inbox `3c501dcdf03fb0a0316873cebd1f932b120e78cc`: database `73439e302c2f095b5ba2e93139530104c71639ef` and inbox `83db686ad3e1feedb7639a2d9fa2716a178dd3cf`.

Fourth-review implementation, after Codex requested changes on database `595f3bbbbf573eccf66af54701261c4ad88313be` and inbox `83db686ad3e1feedb7639a2d9fa2716a178dd3cf`: database `0a4f9446d6c5fb0ad09439c0dc1e49ba1d6e3f4f` and inbox `6755c4779eb252f5294cf3e05380242002352e6f`, which also merges master `af6d94aaf1cdf8820f79e40d613054f4bb09609e`.

Fifth-review implementation, after Codex reported remaining blockers on database `35e2aaf411bd0982f92b2308b36feea46c1ac1bb` and inbox `6755c4779eb252f5294cf3e05380242002352e6f`: database `aaaa4ba0d8181b7351ad260bf160f1d790ce3ea0` and inbox `7faf3b50d9111b7c2761b7f4a3ffd59146d7b93d`. The item-by-item record is `docs/bi/codex-rereview-corrections.json`.

R20 follow-up, after Codex re-reviewed database `6290aeeb6aa7cd60a98c7ade523a07f962ecec92`: database `e473fe7e45e373e8086fb43ee393883354f703bc`. Sales questions that include returns stay signed net sales. Competing sales-and-returns pairs refuse.

R21 follow-up, after Codex re-reviewed inbox `7faf3b50d9111b7c2761b7f4a3ffd59146d7b93d`: inbox `5492cc72504b874dee0fba0ed1f159b3f2ff15f5`. A generic `valor` alias is accepted only for a fully anchored SUM of the expected metric. Production `SELECT TOP` projections still pass.

## Result

The second review's R1–R8 items stay in place. R9–R21 are implemented on top. Invoice counts use commercial series FED, FEF, and FET. Unimplemented grouping and sign qualifiers refuse. Ventas con devoluciones stays signed net sales rather than a returns-only total. A generic `valor` alias needs a verified calculation. A filtered comparison keeps the branch on both periods. Fallback SQL refuses grouping, open months, and unrecognized negations. A late reference cannot pass the deadline. The metric check reads the expected column. A provider timeout no longer substitutes one company-wide total. Each report requester gets a new artifact. Resume follows the newest attempt. Grouped duplicates cannot pass. The catalog has 132 questions. Report jobs stay disabled until `BI_JOBS_ENABLED=1`. The authenticated desk was not run.

The authenticated Inbox desk was not run. The full 100-question live sample was not run. One single-shot failover request fell through to the local model, and that SQL was rejected before execution.

## Codex blockers

| Blocker | Resolution |
|---|---|
| P0-01 benchmark contamination | `ask_nl` uses `ai.capability` and the metric dictionary. It does not import `bi_acceptance`. Dictionary comparisons and the internal exclusion probe no longer pass a question. Judgments split supported, unsupported, ambiguous, unavailable, failed, and unexecuted. `live_accuracy` on the offline report is null. |
| P0-02 checkpoint resume | History is append-only. Resume follows the newest attempt for the same surface, question, dataset, code revision, reference version, and cutoff. A newer failure is retried. |
| P0-03 authenticated E2E | `e2e/bi-acceptance-assertions.ts` requires HTTP 200, rejects an error payload, downloads the file when required, and checks period text. An empty invoice is not a success. Missing credentials raise `ACCEPTANCE_INCOMPLETE`. Offline Playwright proves a simulated HTTP 200 error fails those assertions. |
| P0-04 job ownership | `BI_ACTOR_SECRET` HMAC. Unsigned identity headers are ignored. The API key is not hashed. Status, cancel, result, download, and expiry use the actor. Two users sharing `bikey` cannot read each other's job or file. Background routes return 403 unless `BI_JOBS_ENABLED=1`. |
| P0-05 surfaces | Adapters are `engine`, `vanna_http`, `bff_http`, and `inbox_http`. `full` prints the surfaces it was asked to exercise. Reference SQL and the failover probe use `execute_readonly_query`. An unconfigured HTTP surface is `unexecuted`. |
| P0-06 CI | The unused `exc` binding in `run_kpi_board` is gone. The API-key SHA-256 owner is gone. The CI-safe suite below passed. |

## Evidence

| Check | Result |
|---|---|
| `pytest tests/ -m "not requires_db and not requires_api"` on 2026-12-18 after the R20 sales-with-returns follow-up | 2209 passed, 4 skipped, 36 deselected, 73.77s with `TESTING=true`. The earlier R19–R20 run was 2194 passed, 4 skipped, 36 deselected. |
| Failover `tests/ai/test_bi_failover.py` | 15 passed, including the deadline cap |
| Failover hardening | 9 passed |
| Jobs and health | 7 passed, including two actors and restart expiry |
| Acceptance adversarial, checkpoint, offline | 6 + 5 + 3 passed |
| Answer quality, dictionary, BI routes, invoice grain | Passed inside the 2143-test run, including the exclusion-failure refusal |
| `bi_acceptance.cli offline` | 132 questions, category minimums met, `live_accuracy` null, `business_accuracy` null |
| mypy on the touched BI modules, `--follow-imports=skip` | no issues in 12 files |
| flake8 E9, F63, F7, F82, F841 on the touched modules | 0 |
| Inbox vitest BI, BFF, proxy, picker, and screen access | 27 passed |
| Playwright `e2e/bi-acceptance-offline.spec.ts` | 39 passed. The original nineteen remain, plus verified `valor` aliases, production `SELECT TOP` projections, profit, division, DISTINCT, wrong aggregates, missing metric evidence, contradictory metadata, and ambiguous `1.234`. |
| `ask_nl` failover probe, 2026-12-17 | Exit 0. `path=ask_nl fallback=deterministic local_model=not_invoked`. Total, FET branch, invoice count, and explicit pair matched independent read-only references. The untaxed comparison and the unsupported question executed no SQL. Unsafe SQL was rejected. No amounts printed. The script does not call `deterministic_sql`. |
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
