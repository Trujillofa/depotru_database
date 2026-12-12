# `catalog.quote_search` latency: 22 client timeouts on the 2027-11-07 eval run

Status: **diagnosis only, nothing merged, no client timeout changed.**
Scope: BFF (`depotru_database`). Related eval PR: `depotru-inbox#131`.

## Symptom

The 2027-11-07 EVAL-REAL window produced 22 `catalog_read_failed` records.
The BFF access log for that window shows **269 responses, all HTTP 200**: the
server always answered. The client (`lib/bff.ts`, `CATALOG_TIMEOUT_MS=8000`,
`QUOTE_TIMEOUT_MS=15000`) aborted first, so the failure is a *client-side
timeout caused by reproducible server latency*, not a BFF error and not a
client bug.

## Method

1. **HTTP probe against the live BFF** (`POST http://127.0.0.1:8000/v1/tools/call`,
   tool `catalog.quote_search`, `limit=25`) for the queries the lexical arm
   planned for the 22 ids. 52 calls. The probe used its own 120 s ceiling so the
   measurement never depended on the client timeouts; no timeout was modified.
2. **In-process stage attribution**, 22 calls through `_tool_quote_search` in
   this repo with the BFF's own `LatencyRecorder`
   (`quote_search.magento`, `quote_search.j3`, `quote_search.build`,
   `j3.connect`, `j3.query`, counters `j3.statements` / `j3.phrase_fallback`).
3. **Concurrency check**: 8 probe processes over the same 22 ids (78 calls), to
   rule out in-process contention as the cause of the queue.

Artifacts stay on the analysis host only, anonymised (`idHash = sha256(id)[:12]`,
no message text, no SKUs, no prices): `http.tsv`, `stages.tsv`, `README.md`.

## Results

### a) HTTP against `:8000`

| batch | calls | http=200 | ok | empty | p50 | p95 | max |
|---|---:|---:|---:|---:|---:|---:|---:|
| single client | 52 | 52 | 10 | 42 | 1972 ms | 2627 ms | 4850 ms |
| 8 concurrent | 78 | 78 | — | — | 2919 ms | 3786 ms | 4242 ms |

No single call reached 6000 ms in either batch, and there were zero transport
errors. **The failure does not reproduce on current server code** — but the
per-call cost sits at 25–60 % of the 8000 ms client ceiling, with a tail that
has already been observed above it (see `j3.connect` below).

### b) Stage attribution (22 in-process calls)

| stage | share of call time | p50 | p95 | max |
|---|---|---:|---:|---:|
| `quote_search.j3` | **100 %** | 1788 ms | 4878 ms | 4905 ms |
| `quote_search.magento` | ~0 % | 0 ms | — | 17.3 ms |
| `quote_search.build` | 0 % | 0 ms | — | — |
| `j3.connect` | — | 346 ms | — | **3329 ms** |
| `j3.query` | — | 646 ms | — | 801 ms |

- **20 of 22 queries run two statements** (`j3.phrase_fallback=1`): the phrase
  search returns no rows, so the token search runs again — **each statement
  opens its own connection** (`with Database(...)` inside
  `_quote_search_j3_rows`).
- There is **no embedding and no rerank** in the BFF: `grep -rn
  "embedding\|rerank\|sentence_transformers" src/` returns nothing. Of the three
  candidate stages, only **SQL Server (J3) plus its connection setup** is
  responsible.
- The BFF deadline is checked **before** each statement starts
  (`_require_j3_budget`); a statement already in flight is not cancelled and can
  overrun the budget.

Mechanism: a query with ≥2 tokens and no phrase match costs 2 connections + 2
statements. When connect time queues (3.3 s has been observed), the call exceeds
8 s, the client aborts, the BFF finishes later and logs 200 — exactly the
divergence seen between the run's `transport_failed` records and the 269/269
200s in the access log.

## Proposed fix (client timeouts untouched)

1. **One statement instead of two.** Fold phrase + token fallback into a single
   query with a phrase-match priority `ORDER BY` and `TOP(limit)`. Removes the
   second connect and the second statement: ~1.8 s → ~0.7 s typical, and half
   the exposure to J3.
2. **Reuse the connection.** Pool it, or scope one `Database` per request instead
   of per statement. Saves 250–350 ms per call and removes the 3.3 s connect
   spike.
3. **Driver-level budget.** Pass the remaining budget as the query timeout so J3
   cancels instead of overrunning the deadline; today the cut-off only happens
   between stages.
4. **Observability.** `/v1/metrics/latency` requires a `service`/`admin` key and
   all three platform keys are `public`/`sales`/`b2b` → 403. Without a service
   key the SLO is unobservable; add one, or expose a `scope=tools` summary for
   `public`.

## Verification plan for the fix

- Re-run the same 52-call probe; require `max < 4000 ms` single-client and
  `p95 < 3000 ms` under 8-way concurrency, with row sets identical to the
  baseline for the same queries.
- Assert `j3.statements == 1` and `j3.connect` count == 1 per call in the
  recorder.
- Re-run the 2027-11-07 id set through the lexical arm and require zero
  `catalog_read_failed`.

## Not done in this change

- No client timeout raised or lowered (`lib/bff.ts` untouched).
- No behaviour change merged; this branch only adds this report.
