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

## Catalog

`business_analyzer.bi_acceptance` holds 677 distinct Spanish questions: 377 permanent questions (144 original plus 73 R31 and 160 R31.1 questions) and an independent 300-question set using closed 2023/2024 windows, authored from the metric definitions rather than from the SQL generator. The R31 set adds relative periods, VAT variants, filtered groups/rankings with names, default-VAT comparisons, and near-miss refusals. R31.1 adds grouped period/branch comparisons (brand, vendor, category, customer, product, supplier, branch/day where supported), ratio comparisons, renderer-completeness cases, and near-miss refusals. Counts below are the minimum and the current catalog:

| Category | Minimum | Current |
|---|---|---|
| sales_history | 12 | 137 |
| profitability | 12 | 58 |
| inventory | 12 | 12 |
| customer | 10 | 13 |
| receivables | 10 | 10 |
| product_category | 10 | 40 |
| supplier_brand | 8 | 25 |
| branch_sales | 8 | 134 |
| returns | 8 | 8 |
| invoices | 6 | 41 |
| refusal | 4 | 39 |

Money comparisons use `Decimal` with a tolerance of `0.01`. Percentage comparisons use the 0–1 ratio and reject a percent-point value such as 50 for one half. Reference SQL is read-only and, when it reads `banco_datos`, includes the five canonical exclusions. Vendor, product, and customer groupings/rankings return the code as `clave` with the display name beside it as `nombre`; explicit vendor-name filters must identify one vendor code.

Production `ask_nl` does not import this catalog. Ambiguous, unsupported, and unavailable questions are detected by `business_analyzer.ai.capability` from the business shape of the sentence. Definitional answers (returns stay in the net, the five exclusion codes, ticket counted per document) come from the metric dictionary and still have to contain the expected phrases. A numerical question with no SQL result fails.

Financial NL→SQL is deterministic only: `AIVanna.generate_sql` routes manager reports, then calls the reviewed deterministic parser, query plan and SQL writer, or raises a typed Spanish refusal. It never calls the model and never reads or writes a SQL cache. Every word must be consumed by the plan or be true filler; the plan allows one metric, one grouping and one explicit period (or one comparison pair). Unrecognized qualifiers, second groupings/periods, unsupported combinations and percentage/warehouse/week/subcategory groupings are refused. Questions without a period ask for one; unstated VAT on sales and ticket defaults to gross sales with IVA and is disclosed in the presentation, including credit/cash and document-type queries. Relative-period labels, VAT basis, branch and result limits come from the executed plan, and current periods are marked partial. Vendor, product and customer outputs include display names beside codes. Weekday SQL uses `DATEDIFF` from 1900-01-01 and does not depend on `DATEFIRST` or SQL Server language. J3System warehouse questions require an explicit period; OTIF, PyG, DIAN, quote-conversion, critical-inventory and returns-reconciliation fixed-date reports are refused. AI remains available for report narratives, summaries, and charts, not financial SQL.

Older category names were folded into these areas. The extra questions add monthly trend, a partial November period, weighted margin, negative-margin products, least-profitable products, supplier and product rankings, customer counts, repeat-purchase counts, and an anonymized customer set (`HASHBYTES` of `TercerosID`). Inventory valuation, turnover, coverage, replenishment, retention, inactivity, and company-wide receivables stay `unavailable` because those formulas are not defined here. Customer names are not accepted as filters; `TercerosNombres` is shown only as the display label beside `TercerosID`. Explicit vendor-name filters must match exactly one vendor code in the period.

Commands, from the database worktree with `PYTHONPATH=src`:

```bash
python -m business_analyzer.bi_acceptance.cli offline
python -m business_analyzer.bi_acceptance.cli live --confirm-live --surface engine --limit 1
python -m business_analyzer.bi_acceptance.cli full --confirm-live --surface all
python -m business_analyzer.bi_acceptance.cli category sales_history --confirm-live --surface engine
python -m business_analyzer.bi_acceptance.cli single ventas-001 --confirm-live --surface engine
python -m business_analyzer.bi_acceptance.cli resume --confirm-live --surface engine
python -m business_analyzer.bi_acceptance.cli compare ~/.cache/depotru-bi-acceptance/engine-latest.json
```

 Surfaces are independent. `engine` calls `ask_nl`. `vanna_http` calls standalone Vanna `/api/v0/generate_sql` and `run_sql`. `bff_http` calls `POST /v1/bi/ask`. `inbox_http` calls the authenticated Inbox `/api/bi/ask`. `full --surface all` prints every requested surface. A missing URL or cookie is `unexecuted`, not a pass and not evidence for another surface. Reference reads use `execute_readonly_query`.

## Row limits and staging configuration

Production defaults stay small for the interactive desk:

| Component | Env var | Production default | Isolated staging |
|---|---|---:|---:|
| BFF `/v1/bi/ask` | `BI_ASK_MAX_ROW_LIMIT` | 500 | 5,000 |
| Vanna `/api/v0/run_sql` | `MAX_DISPLAY_ROWS` | 100 | 5,000 |
| Acceptance adapters | `BI_ACCEPTANCE_ROW_LIMIT` | 5,000 (only used by acceptance) | 5,000 |

Before sending any live question, the acceptance CLI validates that the selected
HTTP surfaces allow at least the acceptance row limit. Invalid, non-positive,
or excessive values (over 50,000) are rejected. BFF requests above its maximum
return a validation error; Vanna reports `row_limit`, `returned_row_count`,
`total_row_count`, `truncated`, and a Spanish `warning` that its UI displays.
Engine, BFF and Inbox responses disclose the same truncation through
`presentation.truncated` and `presentation.limitations`. The acceptance
adapters fail an unexpected truncated response instead of comparing a prefix.
The four unrestricted grouped comparisons by customer are explicit
`truncated_grouped_pair` cases: they require the row cap to be reached, an
ordered prefix that matches the independent reference row-for-row, and the
truncation warning on the surface. The anonymized customer-set question
requires 5,000-row staging limits to return all rows. Production keeps the
smaller limits; large production result sets should use pagination or
controlled exports, not raised globals.

Resume reuses a result only when the newest attempt for that surface, question, dataset fingerprint, code revision, reference version, and reporting cutoff succeeded. A newer failure in the same context is retried. Older attempts stay in the history and are not reused. A different context does not overwrite another context's history. Writes take an exclusive lock and replace the file atomically. An empty selection is not a success.

Live commands require `--confirm-live`. Raw rows stay under `BI_ACCEPTANCE_CACHE` (default `~/.cache/depotru-bi-acceptance`) and are not committed. The public summary reports supported, unsupported, ambiguous, unavailable, failed, and unexecuted counts. It does not treat the offline structural report as live accuracy.

## What was executed on 2026-12-16

- Offline catalog on 2026-12-20: 677 questions (377 permanent + 300 independent, including the 73 R31 and 160 R31.1 questions), every category at or above its minimum, `live_accuracy=null`, `business_accuracy=null`. This does not call a model or the database.
- CI-safe pytest on 2026-12-17: 2104 passed, 4 skipped, 36 deselected. The four skips remain the pre-existing formatting tests.
- One application failover probe on 2026-12-17 calls `ask_nl` with the primary forced down. It does not choose the SQL itself. The supported total, Calle 5 filter, invoice count, and explicit comparison matched independent read-only references. An untaxed comparison and an unsupported question executed no SQL. `local_model=not_invoked`. No amounts were printed.
- One manager data profile for November 2026, measured on 2026-12-15. Only phase durations were printed. See the operations runbook.
- The full 100-question live sample was not executed.

Inbox and standalone Vanna share the BFF `ask_nl` envelope for NL answers. The standalone Flask table still renders the dataframe; its user-facing SQL and chart errors now use the same Spanish public messages.
