# Business acceptance

## Metric dictionary

`business_analyzer.analysis.metrics.dictionary` publishes 25 metrics. Twenty-one have a canonical definition. These four stay unavailable and must not be filled with a guessed formula:

- `cartera_abierta` — only `bi.customer_ar_summary` for one `terceros_id`
- `rotacion_existencias` — only the rotación report runner
- `presupuesto` — `available=false` when the source does not respond
- `flete_transporte` — not subtracted from gross margin

Gross profit is `SUM(TotalSinIva) - SUM(ValorCosto)`. Margin divides that profit by `SUM(TotalSinIva)`. IVA is `SUM(TotalMasIva - TotalSinIva)`. Returns stay in the net unless the question excludes them. Document counts use distinct `DocumentosCodigo` plus `NumeroDocumento`.

Branches: Calle 5 is `FET`, Almacén Principal is `FED`, Sika Center is `FEF` (warehouse `FLO`). The business timezone is `America/Bogota`.

On 2026-12-15 a read-only `INFORMATION_SCHEMA` query reported `banco_datos.Fecha` as `date`. For that type, `Fecha BETWEEN` the first and last calendar day matches the half-open range used by the benchmark reference SQL. The manager predicates were left unchanged.

## 100-question catalog

`business_analyzer.bi_acceptance` holds 100 distinct Spanish questions:

| Category | Count |
|---|---|
| ventas_periodo | 12 |
| sucursal | 10 |
| marca | 8 |
| categoria | 8 |
| margen | 8 |
| devoluciones | 6 |
| exclusiones | 6 |
| iva | 5 |
| vendedor | 6 |
| cartera | 6 |
| rotacion | 5 |
| factura_ticket | 8 |
| comparativo | 6 |
| ambiguedad_no_soportado | 6 |

Money comparisons use `Decimal` with a tolerance of `0.01`. Percentage comparisons use the 0–1 ratio and reject a percent-point value such as 50 for one half. Reference SQL is read-only and, when it reads `banco_datos`, includes the five canonical exclusions. Vendor questions count distinct `vendedor_codigo` and do not select names.

Production `ask_nl` does not import this catalog. Ambiguous, unsupported, and unavailable questions are detected by `business_analyzer.ai.capability` from the business shape of the sentence. Definitional answers (returns stay in the net, the five exclusion codes, ticket counted per document) come from the metric dictionary and still have to contain the expected phrases. A numerical question with no SQL result fails.

The catalog distribution is unchanged. Two sucursal totals were replaced, inside the same count of 10, by a branch member set and a grouped total. Category ranking, margin percentage, a zero-result brand, and the definitional text items use those comparisons. Customer-name sets are omitted because they are personal data; the branch member set is the set comparison. An empty result is judged and unit-tested. It is not an extra catalog row, so the suite stays at 100 questions rather than 101.

Commands, from the database worktree with `PYTHONPATH=src`:

```bash
python -m business_analyzer.bi_acceptance.cli offline
python -m business_analyzer.bi_acceptance.cli live --confirm-live --surface engine --limit 1
python -m business_analyzer.bi_acceptance.cli full --confirm-live --surface all
python -m business_analyzer.bi_acceptance.cli category ventas_periodo --confirm-live --surface engine
python -m business_analyzer.bi_acceptance.cli single ventas-001 --confirm-live --surface engine
python -m business_analyzer.bi_acceptance.cli resume --confirm-live --surface engine
python -m business_analyzer.bi_acceptance.cli compare ~/.cache/depotru-bi-acceptance/engine-latest.json
```

Surfaces are independent. `engine` calls `ask_nl`. `vanna_http` calls standalone Vanna `/api/v0/generate_sql` and `run_sql`. `bff_http` calls `POST /v1/bi/ask`. `inbox_http` calls the authenticated Inbox `/api/bi/ask`. `full --surface all` prints every requested surface. A missing URL or cookie is `unexecuted`, not a pass and not evidence for another surface. Reference reads use `execute_readonly_query`.

Resume reuses a receipt only when the surface, question id, dataset fingerprint, code revision, reference-query version, and reporting cutoff all match and the earlier receipt succeeded. Failed and unexecuted questions run again. A later failure does not erase a successful receipt. Checkpoint writes are atomic.

Live commands require `--confirm-live`. Raw rows stay under `BI_ACCEPTANCE_CACHE` (default `~/.cache/depotru-bi-acceptance`) and are not committed. The public summary reports supported, unsupported, ambiguous, unavailable, failed, and unexecuted counts. It does not treat the offline structural report as live accuracy.

## What was executed on 2026-12-16

- Offline catalog: `ok=true`, 100 questions, `error_count=0`, `live_accuracy=null`. This does not call a model or the database.
- CI-safe pytest: 2077 passed, 4 skipped, 36 deselected. The command and the skips are in `final-acceptance-report.md`.
- One isolated failover request on 2026-12-16. The primary cloud call was forced down and the router made one local generation. The SQL failed the read-only gate, so it was not executed and `match=false`. An earlier loop that tried several models is not evidence of automatic failover.
- One manager data profile for November 2026, measured on 2026-12-15. Only phase durations were printed. See the operations runbook.
- The full 100-question live sample was not executed.

Inbox and standalone Vanna share the BFF `ask_nl` envelope for NL answers. The standalone Flask table still renders the dataframe; its user-facing SQL and chart errors now use the same Spanish public messages.
