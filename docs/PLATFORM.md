# Depotru Platform — Multi-Module Architecture

> Phase 0 skeleton (2026-07). Extends `depotru_database` BI into a shared spine for Magento assistant, CRM, WMS, and catalog.

## Three systems

| Plane | Role |
|-------|------|
| SmartBusiness + J3System (MSSQL) | Main BI / store sales / contabilidad |
| b2c.smart-business.app | ERP → Magento stock/price feed (do not replace blindly) |
| depositotrujillo.co (Magento) | B2C storefront + ops toolkit |

## Packages

```
src/depotru_kernel/          # documents, money, attribution, auth audiences
src/depotru_tools/           # capability registry + builtins
src/depotru_integrations/    # magento REST, affinity CSV contract
src/modules/{bi,assistant,crm,wms,catalog}/
src/apps/api/v1.py           # FastAPI /v1 routes
```

Legacy `business_analyzer` remains the bulk of BI implementation; modules grow services on top of the kernel.

### AI package map

`src/business_analyzer/ai/base.py` is a **compat facade** (re-exports), not the implementation monolith.

| Module | Role |
|--------|------|
| `ai/llm.py` | `retry_on_failure`, `create_ai_client`, `LLMMixin` |
| `ai/sql_routing.py` | classifiers, SQL templates, document-exclusion repair |
| `ai/sql_runtime.py` | `generate_sql`, `run_sql`, MSSQL connect |
| `ai/manager_report_routing.py` | manager-report detect/parse/build |
| `ai/summaries.py` | currency normalize + `generate_summary` |
| `ai/vanna.py` | composed `AIVanna` |
| `ai/training.py` / `ai/charts.py` | already split (unchanged) |

## Stable BFF (production-style)

```bash
./scripts/ops/install_stable_bff.sh   # user systemd: depotru-bff + depotru-bff-tunnel
systemctl --user status depotru-bff depotru-bff-tunnel
cat deploy/bff/last_tunnel_url.txt    # current public URL (quick mode)
```

- **BFF** always on `:8000` (survives reboot with linger).
- **Tunnel**: quick mode auto-updates Magento `base_url` (hostname changes on restart).
- **Named tunnel** (fixed `bff.depositotrujillo.co`): needs Cloudflare account access →
  `./scripts/ops/setup_named_tunnel.sh` + `CLOUDFLARE_TUNNEL_TOKEN` (see `deploy/bff/README.md`).

## API v1

Run: `python src/api.py` → `http://localhost:8000`
Or systemd: `depotru-bff.service`

| Endpoint | Purpose |
|----------|---------|
| `GET /v1/health` | Kernel + exclusions |
| `GET /v1/tools` | Tools allowed for audience |
| `POST /v1/tools/call` | Invoke a tool |
| `GET /v1/metrics/latency` | Aggregate stage timings/counters (service/admin only) |
| `POST /v1/assistant/chat` | Storefront assistant BFF (tool stub) |
| `GET /v1/affinity/contract` | Versioned Magento CSV contract |
| `POST /v1/tools/call` `catalog.quote_search` | Agent quote: J3 list price + website-allowlist stock + storefront URL |
| `POST /v1/tools/call` `catalog.quote_for_customer` | Sales only. Net `AdmPrecios` before IVA, unit UND, stock per site warehouse (Neiva: ALM, BD6, SUR, DIS, BOD; Florencia: FLO). Fails closed. No writes. |
| `POST /v1/tools/call` `catalog.resolve_customer_phone` | Sales only. One usable tariff for that phone becomes the `TercerosID`. Several usable tariffs, a junk phone, or no list fails closed. No price and no writes. |

### Auth

- `API_KEY` + header `X-API-Key` (legacy shared key)
- Optional `X-Audience: public|customer|sales|warehouse|admin|service|agent`
- Or `PLATFORM_API_KEYS=pub:public,svc:service` (key→audience map)

**Storefront Magento proxy** should use a **public**-scoped key only:

```bash
export PLATFORM_API_KEYS="storefront-secret:public,ops-secret:service"
```

### Latency attribution and per-call deadlines

A `catalog.quote_search` call runs three sequential stages (optional Magento
display lookup, J3 price/IVA/stock authority with a phrase→token fallback, and
product building) behind one HTTP call, so the end-to-end number cannot say
which stage ate the caller's budget.
`GET /v1/metrics/latency` exposes in-process aggregates for exactly that:

| Stage | What it measures |
|-------|------------------|
| `quote_search.magento` | optional display enrichment (`search_products`) |
| `quote_search.j3` | J3 price/IVA/stock lookup (both attempts, if any) |
| `j3.connect` | opening the per-request `Database` connection |
| `j3.query` | the J3 statement itself |
| `quote_search.build` | `build_product` validation / Decimal conversion |
| `tools.admission` | wait between request receipt and handler start |
| `http.tools_call`, `http.assistant_chat` | end-to-end request time |

Counters: `quote_search.calls|ok|empty|j3_error|magento_error|deadline_exceeded`,
`quote_search.magento_skipped_deadline`, `j3.statements`,
`j3.phrase_fallback`, `j3.fallback_skipped_deadline`, `j3.skipped_deadline`,
`quote_skus.calls|deadline_exceeded`; gauges `tools.active`, `http.active`
(current + peak).

Guarantees: labels are fixed stage names written by this repository (never
query text, SKU, customer, session or header values), storage is bounded per
stage (`BFF_LATENCY_SAMPLES`, default 512), recording never raises into a
request, and the endpoint requires a `service` or `admin` key.

Deadlines: a tool with a published client timeout (`catalog.quote_search`,
`catalog.quote_skus` — the inbox client aborts at 8 s per tool) receives an
absolute budget anchored at request receipt:

```bash
BFF_TOOL_DEADLINE_SEC=8      # client wall clock
BFF_DEADLINE_MARGIN_SEC=0.25 # answer before the client aborts
BFF_MAGENTO_BUDGET_SEC=2     # cap for the optional enrichment
BFF_J3_RESERVE_SEC=2         # time kept for the J3 authority
BFF_J3_MIN_BUDGET_SEC=1.5    # minimum to start a J3 statement
```

Spending the budget fails closed with `{"status":"error","reason":"deadline_exceeded"}`
instead of a false `empty`: telling a customer a product does not exist because
the server ran out of time is worse than a retry. Tools outside that list, and
callers that pass `deadline=None`, keep their previous unbounded behavior.

Reproduce the acceptance measurement offline (fake downstreams, no DB, no
network, no server):

```bash
PYTHONPATH=src BFF_LATENCIA_BATCHES=100 \
  pytest tests/platform/test_bff_chat_offload.py -q -s
# LATENCY_MEASUREMENTS={"baseline":{...},"mixed":{...},"ratio_p95":1.01,...}
```

`/v1/assistant/chat` is a sync endpoint on purpose: FastAPI runs it in the
worker threadpool, so a chat turn (deterministic routing, optional synchronous
LLM call, JSONL logging) can no longer starve concurrent `/v1/tools/call`
requests. See `docs/reference/bff-concurrency-diagnosis.md`.

### Storefront assistant contract

Magento module `DepositoTrujillo_Assistant` (sibling repo) proxies:

```http
POST {BFF}/v1/assistant/chat
Content-Type: application/json
X-API-Key: <public-scoped key>
X-Audience: public

{"message":"¿dónde están las sedes?","session_id":null,"locale":"es_CO"}
```

Response:

```json
{"reply":"...","session_id":"...","tools_used":["info.branches"],"grounded":true,"mode":"stub_tools"}
```

Browser only calls same-origin `/assistant/chat/post` (form_key + message). API key never leaves Magento.

### Hybrid stub-first LLM

Routing is **deterministic first** (greetings, sedes, cart, problem guides, product
name search). Only when the stub would return generic help does the optional LLM
run, calling **public** registry tools (`info.branches`, `catalog.search_products`).

```bash
# Enable on BFF (uses GROK_API_KEY from .env)
export ASSISTANT_LLM=1
# optional:
# export ASSISTANT_LLM_MODEL=grok-4-1-fast-non-reasoning
systemctl --user restart depotru-bff
```

- Default **off** (CI / no key → same stub-only behavior).
- Response `mode`: `stub_tools` | `llm_tools`.
- Never invents prices/stock; no SKU language; no attribution tools.

### Chat question log (JSONL)

Each `POST /v1/assistant/chat` appends one line (never fails the request):

```bash
# Path (override with ASSISTANT_CHAT_LOG)
data/assistant/chat_log.jsonl

# Recent questions without a matched problem guide
jq -r 'select(.guide_id == null) | .message' data/assistant/chat_log.jsonl | tail -50

# Top matched guides
jq -r '.guide_id // "none"' data/assistant/chat_log.jsonl | sort | uniq -c | sort -rn
```

Fields: `ts`, `session_id`, `message` (≤500), `reply_preview` (≤200), `tools_used`,
`guide_id`, `product_query`, `grounded`. No API keys or full tool payloads.

To cluster unmatched questions (redacted, read-only) see
[reference/chat-log-guides-mining.md](reference/chat-log-guides-mining.md).

### Product deep links

When Magento REST search returns `url_key`, replies include PDP URLs:

`• Nombre del producto — https://www.depositotrujillo.co/{url_key}.html`

Env: `MAGENTO_STOREFRONT_URL` (preferred), `MAGENTO_BASE_URL`, optional
`MAGENTO_PRODUCT_URL_SUFFIX` (default `.html`). banco_datos fallback shows names only.

### Magento stock (optional)

```bash
export MAGENTO_BASE_URL=https://www.depositotrujillo.co
export MAGENTO_ACCESS_TOKEN=...
```

Enables live `inventory.sellable_qty` (MSI − SafetyStock policy).

## Affinity bridge

Contract version **1.0.0** — see `depotru_integrations.affinity.contract`.

Producer: `business_analyzer.analysis.magento_related_export`
Consumer (Magento repo): `scripts/catalog/apply_crosssell_merge_bulk.py`

### E2E dry-run

```bash
# Local export + Magento --dry-run (no DB writes)
PYTHONPATH=src python scripts/analysis/run_affinity_magento_e2e_dry_run.py \
  --affinity ~/business_reports/top_10_related_products_per_sku.csv \
  --output-dir data/export/affinity_e2e_dry_run \
  --limit-skus 50

# SSH validate SKUs on Magento (still no writes)
PYTHONPATH=src python scripts/analysis/run_affinity_magento_e2e_dry_run.py \
  --affinity ~/business_reports/top_10_related_products_per_sku.csv \
  --limit-skus 25 --validate-remote
```

Reports: `reports/AFFINITY_E2E_DRY_RUN_*.md`

## Next

1. Enable `ASSISTANT_LLM=1` on production BFF when ready (Grok key in `.env`)
2. Live sellable qty (`MAGENTO_*` on BFF) + optional stock tool in LLM allowlist
3. Named Cloudflare tunnel when account token available
4. CRM / WMS modules
5. Split `AIVanna` routing into tools

See also: `docs/ROADMAP.md`, sibling repo `depositotrujillo.co` `custom-modules/DepositoTrujillo/Assistant/`.
