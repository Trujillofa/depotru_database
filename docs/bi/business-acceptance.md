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

Money comparisons use `Decimal` with a tolerance of `0.01`. Reference SQL is read-only and, when it reads `banco_datos`, includes the five canonical exclusions. Vendor questions count distinct `vendedor_codigo` and do not select names. Exact catalog refusals for ambiguous, unsupported, and unavailable questions return before SQL generation.

Commands, from the database worktree with `PYTHONPATH=src`:

```bash
python -m business_analyzer.bi_acceptance.cli offline
python -m business_analyzer.bi_acceptance.cli live --confirm-live --limit 1
python -m business_analyzer.bi_acceptance.cli full --confirm-live --surface both
python -m business_analyzer.bi_acceptance.cli category ventas_periodo --confirm-live
python -m business_analyzer.bi_acceptance.cli single ventas-001 --confirm-live
python -m business_analyzer.bi_acceptance.cli resume --confirm-live
python -m business_analyzer.bi_acceptance.cli compare ~/.cache/depotru-bi-acceptance/vanna-latest.json
```

Live commands require `--confirm-live`. Raw rows stay under `BI_ACCEPTANCE_CACHE` (default `~/.cache/depotru-bi-acceptance`) and are not committed. The public summary contains counts only.

## What was executed on 2026-12-15

- Offline catalog: `ok=true`, 100 questions, `error_count=0`. This does not call a model or the database.
- Focused pytest: failover, hardening, answer quality, jobs/health, dictionary, acceptance, BI routes, and invoice grain. Counts are in `final-acceptance-report.md`.
- One isolated live failover probe. The primary cloud call was forced down. Ollama produced read-only SQL, the SQL was executed once, and the numeric result matched the independent reference within `0.01`. The value was not printed.
- One manager data profile for November 2026. Only phase durations were printed. See the operations runbook.
- The full 100-question live sample was not executed.

Inbox and standalone Vanna share the BFF `ask_nl` envelope for NL answers. The standalone Flask table still renders the dataframe; its user-facing SQL and chart errors now use the same Spanish public messages.
