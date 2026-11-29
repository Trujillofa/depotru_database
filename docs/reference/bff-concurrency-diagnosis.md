# BFF concurrency: diagnosis and proposed next step (no implementation)

Task: `t_3c13e368` / BFF-CONCURRENCIA. Source baseline:
`d223549c63b3e753dc986613d20d40cd6e041c0a`, branch `hermes/bff-concurrencia`.
Local measurements: 2026-11-28 (America/Bogota), Python 3.12.12,
pytest 9.0.3, AnyIO 4.13.0. This PR changes documentation only.

> **Implemented afterwards** in the follow-up card BFF-LATENCIA (`t_4ddbc1fc`):
> `/v1/assistant/chat` is now a sync endpoint (threadpool), `catalog.*` calls
> carry an absolute per-call deadline, and `catalog.quote_search` records stage
> attribution exposed by `GET /v1/metrics/latency`. See
> [docs/PLATFORM.md § Latency attribution and per-call deadlines](../PLATFORM.md#latency-attribution-and-per-call-deadlines)
> and `tests/platform/test_bff_chat_offload.py` for the re-measurement.
> Diagnosis numbers below are unchanged history.

## Decision summary

**The checked-in `/v1/tools/call` route does NOT serialize three calls on the
ASGI event loop.** It is already a synchronous FastAPI endpoint, intentionally
offloaded to worker threads. Do not implement another `async -> sync` fix or
increase uvicorn workers on the assumption that this fix is missing.

There IS a remaining event-loop blocking path: `/v1/assistant/chat` calls the
synchronous assistant directly from `async def`. Mixed traffic through this
route can delay tools requests in the same worker. Whether the affected inbox
requests actually shared this traffic, whether the running revision matches
this baseline, and where the reported 23 timeouts spent their time are **not
established by this offline diagnosis**.

The task supplies **23/400 `catalog.quote_search` + `transport_failed`** from an
EVAL-REAL labelled **2026-11-30**. That date is later than this local execution;
treat the count/date as owner-provided incident context, not a measurement
reproduced here. No real questions, customer logs or live service were read.

## Evidence by suspect

Line references below refer to the baseline commit above.

| Suspect | Evidence | Conclusion and limits |
| --- | --- | --- |
| Single uvicorn worker | `deploy/bff/depotru-bff.service:19-23` starts `uvicorn api:app`, no explicit `--workers`. `src/api.py:228` also has no worker count. | Checked-in launch defaults to a single worker absent an external worker setting. Neither active process arguments nor environment files were inspected. A single worker can run concurrent blocking I/O through its threadpool; this alone is NOT proof of serialization. |
| Minimal BFF vs BI app | `src/apps/api/bff.py:59-82` creates an app and includes the shared router at line 76; `src/api.py:17,31` mounts the SAME router. | Both entrypoints use the same tools endpoint. The offline test uses `create_app`, not the BI application's heavy imports. The deployed entrypoint/revision remains unverified. |
| Tools blocking event loop | `src/apps/api/v1.py:120-136`: `def call_tool`, direct synchronous `reg.call` at 131. Existing `tests/platform/test_bff_event_loop.py:33-66` checks overlap with two sleeping calls. | Already offloaded by FastAPI. Actual quote handler + fake downstreams reaches peak **3** simultaneous handlers in this diagnosis. Historical async-wrapper negative control fails at peak **1**. |
| Assistant blocking event loop | `src/apps/api/v1.py:139-157`: `async def assistant_chat` calls `run_assistant_turn` without offload; synchronous logging at 161-172. `src/modules/assistant/chat.py:727-749` runs deterministic and optional synchronous LLM paths. | A genuine remaining blocking path. A synthetic 120 ms assistant delays a 20 ms scheduled loop witness until after chat exits (125.545 ms total). This is not evidence that inbox EVAL used this route. |
| Legacy BI routes | `src/api.py:101-109,144,189,215` offload DB/analysis work with `run_in_executor`. | They do not provide evidence of a global application mutex; their executor is not necessarily the AnyIO limiter used by sync FastAPI endpoints. |
| Global application lock / queue | `src/depotru_tools/registry.py:79-93` directly checks scope and calls the handler. `src/depotru_tools/builtins.py:490-574` has no lock, semaphore or global queue. | No request-wide serialization primitive in the inspected quote-search call chain. Normal threadpool admission can queue at saturation. Local default limiter is **40** tokens, not 1. This is a local runtime observation, not a production setting. |
| Quote cache single-flight | `src/depotru_tools/quote_cache.py:84-130`: short map lock, then per-key `Event.wait()` at 108; computation is outside the lock. Cache use is in `src/depotru_tools/builtins.py:577-675` (`quote_skus`). | Same-key deduplication exists for exact-SKU tool, not the `quote_search` handler at 490-574. It is not a global quote-search lock. A hung flight can occupy waiting threads; not demonstrated in this incident. |
| DB pool size / acquire wait | `src/business_analyzer/core/database.py:99-142`: `max_size=10`, idle timeout 300 seconds; overridden per instance at 181-184 by `DB_POOL_SIZE` / `DB_POOL_TIMEOUT`. Acquire at 109-122 releases the lock BEFORE creating a connection. | `max_size` bounds retained IDLE connections, not active connections. `_in_use` is a counter, not a semaphore. No timed acquisition queue or enforced active cap exists here. Increasing `DB_POOL_SIZE` is not a fix for an acquisition queue that does not exist. Closing expired idle connections happens under the per-instance lock. |
| Pool recycling / retries | `database.py:113-121` drops expired idle connections; `:296-332` creates/connects and checks `SELECT 1`; `:343-355` returns or closes; `:438-487` pings and retries transient failures. | There is idle expiry, not a max-lifetime recycler. Defaults: 2 query retries plus initial attempt, sleeps 1.5 / 3.0 seconds; login/query timeouts come from `Config.DB_LOGIN_TIMEOUT` / `Config.DB_TIMEOUT` (effective values not read). No end-to-end deadline or request-cancellation bridge is visible. These waits lengthen an individual request and can consume worker capacity. |
| Single shared J3 connection | `src/depotru_tools/builtins.py:442-448` creates a NEW `Database` context per SQL statement; `database.py:179-184` owns `_connection` and pool per instance. `src/business_analyzer/core/db_factory.py:21-29,36-76` offers thread-local reuse, but this quote path does NOT call it. | Quote-search calls do not share a singleton J3 connection in this source. Fresh instances also mean no useful cross-request idle-pool reuse. Never move one `Database` object across threads as a proposed shortcut. DB-server resource/lock contention remains possible and was not measured. |
| HTTP client serialized globally | `src/depotru_integrations/magento/client.py:20-33,43-65`: per-client config and blocking `urllib.request.urlopen`; no shared session lock or one-connection client pool. `builtins.py:517-533` instantiates it per quote call. | No client-side global concurrency-1 constraint here. HTTP is blocking WITHIN a handler; the configured default timeout is **30 seconds**, independent of an inbox timeout. Upstream Magento capacity is unknown. |
| Serial downstream stages inside one request | `builtins.py:513-533`: Magento search finishes (or fails) BEFORE J3 starts. `:481-487`: phrase search, then token fallback when empty (up to two SQL calls). `src/depotru_tools/catalog_query.py:83-118` builds normalized name LIKE filters. `src/business_analyzer/core/j3system_website_stock.py:209-220` aggregates inventory then filters. | Confirmed sequential work per request, NOT cross-request serialization. Magento timeout plus J3/fallback/retries can exceed a client budget without any global queue. Actual per-stage attribution is required before selecting a fix. |

Prior evidence, NOT rerun here:
[`j3-quote-sku-lookup-explain.md`](j3-quote-sku-lookup-explain.md) records
~2.4 seconds warm SQL and 12.0 / 21.2 seconds with 6 / 12 parallel fresh
connections, and an inventory aggregate scan in the plan. It explicitly leaves
name search unchanged. This makes J3 query contention a credible alternative
hypothesis, but does not establish the present incident's cause or latency at
three concurrent calls.

## Local experiment: 1 vs 3 concurrent quote requests

No listener, TCP connection, DB, customer data, environment file, production
service, or ports `:8000` / `:8001` are used. `httpx.ASGITransport` invokes the
real `create_app()` router, API-key dependency, registry, quote-search handler
and response model in-process. The base URL is only an ASGI transport label.
The synthetic key mapping is created by the test.

Only downstream seams are replaced: `MagentoConfig.from_env` returns a fake
configuration, `MagentoRestClient.search_products` sleeps **40 ms**, and
`builtins._quote_search_j3` sleeps **80 ms**. Both return empty arrays. Thus the
real handler executes its Magento-then-J3 sequence and returns `status=empty`.
This measures scheduling/queue effects, NOT SQL, network throughput, product
formatting, phrase fallback, real timeout incidence or production p95.

For each case: one warm-up excluded, **20 batches**, concurrency 1 (20 requests)
or 3 (60 requests), closed-loop batches without inter-batch delay. Quantiles
use nearest rank `sorted(values)[ceil(N*q)-1]`, not a fitted distribution.
Latency starts at the shared batch epoch, so loop-blocked requests cannot hide
queue time by starting their stopwatch late. Queue is batch epoch to entry to
the real handler; it includes authentication/scheduling overhead, not only an
executor acquisition. In the concurrency-1 limiter control, response completion
can also wait behind subsequent synchronous work; batch p95 is reported too.

Final measurement after formatting the harness:

| Local thread tokens | Concurrent | Requests | p50 ms | p95 ms | Queue p95 ms | Batch p95 ms | Peak handlers |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 40 (observed default) | 1 | 20 | 121.343 | 121.504 | 0.798 | 121.549 | 1 |
| 40 (observed default) | 3 | 60 | 122.329 | 123.357 | 2.315 | 123.658 | 3 |
| 1 (forced local control) | 1 | 20 | 121.322 | 121.513 | 0.713 | 121.557 | 1 |
| 1 (forced local control) | 3 | 60 | 363.190 | 363.731 | 242.286 | 363.792 | 1 |

Ratios (3 concurrent / 1):

- Current/default: **p50 1.008x; p95 1.015x**.
- Forced one-token queue: **p50 2.994x; p95 2.993x**.

These results reject unconditional cross-request serialization in this source's
normal tools route. They demonstrate that the harness detects a real capacity-1
queue, not that production has one. Twenty batches give a local screening
measurement, not a stable production SLO estimate.

### RED first and real output

Before taking baseline measurements, the harness reconstructed the historical
failure in memory only: an `async def` endpoint directly calls the existing
synchronous `v1.call_tool`. No source endpoint was modified. With
`DIAGNOSTIC_RED=1`, the three-handler overlap assertion failed:

```text
E   AssertionError: serialized: peak=1
E   assert 1 == 3
1 failed, 1 warning in 10.25s
```

Without that negative-control flag, using the actual route:

```text
8 passed, 2 warnings in 15.67s
```

That run includes the measurement test and the 7 existing BFF event-loop/app
tests. After formatting, the measurement alone passed in 15.28 seconds and
produced the table above. The additional real `/assistant/chat` synthetic probe
passed separately:

```text
CHAT_EVENTS=["chat-enter", "chat-exit", "witness"]
CHAT_ELAPSED_MS=125.545
1 passed, 1 warning in 0.33s
```

The witness coroutine schedules `asyncio.sleep(0.02)` BEFORE sending chat; its
wakeup is blocked by the 120 ms synchronous fake assistant. Logging is replaced
with a no-op, so the probe cannot write conversational logs.

## Proposal: owner decision required

**Recommended decision: approve a follow-up diagnosis/implementation scope,
not a worker-count increase and not an unconditional serialization fix.** No
proposal below is implemented or authorized for deployment by this PR.

1. **Attribute time before optimizing (estimated 0.5–1 engineering day).**
   Add aggregate metrics for end-to-end `quote_search`, worker admission delay,
   Magento duration, J3 connect, J3 query/attempt count, phrase fallback, active
   calls and loop lag. Use a non-PII correlation ID only; never query text,
   SKU, customer or credentials as metric labels. Confirm running revision,
   entrypoint and worker settings through a separately authorized operational
   check. Reproduce with 1 and 3 synthetic concurrent requests on isolated test
   infrastructure, not the reserved ports. Risk: low/moderate instrumentation
   overhead and accidental sensitive labels; verify schema and overhead first.
2. **Remove the confirmed residual loop blocker (0.5–1 day including tests).**
   Change `assistant_chat` to a sync endpoint, or offload its COMPLETE blocking
   turn AND logging via `run_in_threadpool`. Keep auth/scope, response contract
   and thread-local DB lifecycle unchanged. Audit the async health path at
   `v1.py:100-108` before extending the same pattern to it. This fixes mixed
   traffic fairness, not proven quote-search SQL slowness. Risk: shared assistant
   state, thread-local connection lifecycle, and shared AnyIO token saturation;
   regression tests must exercise chat plus tools concurrently. Do not blanket
   offload twice or share a DB connection across threads.
3. **Bound per-request downstream work (1–2 days, design review first).**
   Propagate one deadline compatible with the calling transport's actual budget
   (not verified here). Give optional Magento enrichment a short sub-budget or
   defer it when unavailable; preserve J3 as price/IVA/stock authority. Bound
   retries and admission; measure queues explicitly. Cancelling an await does
   NOT reliably stop blocking urllib/pymssql work, so use driver timeouts and
   an explicit connection/concurrency lifecycle rather than abandoning unlimited
   threads. Risk: changed display enrichment and increased upstream load if
   stages are naively parallelized. Do not parallelize Magento/J3 by default.
4. **If timings identify SQL, separate candidate discovery from stock/pricing
   hydration (2–4 days, conditional).** Resolve bounded name-search candidates
   first, then fetch exact-SKU prices/stock using the existing batch contract.
   Verify identical ranking, material/dimension guards, phrase fallback,
   maximum results, IVA/Decimal semantics and website warehouse allowlist.
   Risk: search-semantic regressions and ORM/SQL plan surprises. Reuse the
   existing exact-SKU tool when codes are already known; it does not replace
   arbitrary name search. No index/DB changes are proposed for execution here.

Estimates are engineering ranges, not measured runtimes or commitments. Each
implementation is a separately authorized PR; no merge, service restart, pool
knob change, deploy or migration follows automatically from this report.

### Acceptance metric for a future fix

Primary: **end-to-end `catalog.quote_search` p95 with 3 simultaneous requests**,
measured at the caller from a shared dispatch epoch, against the SAME synthetic
workload/configuration before and after. Use at least 100 independent batches
per case with cold/warm state reported, and disclose sample size/quantile method.
Report p50, p95, 3/1 ratios, success/error/timeout counts, admission wait, stage
p95s, active requests and event-loop lag. Do not omit timed-out requests from
latency: record censoring and deadline misses separately.

- Scheduling gate: 3/1 p95 ratio **<= 1.25** with fixed-latency fake downstreams
  and peak **3** quote handlers, including mixed chat traffic. The tools-only
  baseline already passes; success must not be claimed as a new improvement.
- Real-path target: 3-concurrent p95 **<= 80% of the caller deadline** and zero
  transport timeouts in the controlled run; the deadline must be verified before
  assigning an absolute millisecond target. Compare to the measured pre-change
  three-concurrent baseline, not these fake 120 ms numbers.
- Require unchanged quote correctness and failure-closed behavior, and no
  unbounded growth in DB connections, threads or outstanding upstream requests.

## Gates and publication limits

With `PYTHON_DOTENV_DISABLED=1 PYTHONPATH=src TESTING=true AI_PROVIDER=grok`:

```text
python -m pytest tests/ -q -m 'not requires_db and not requires_api'
1905 passed, 4 skipped, 36 deselected, 27 warnings in 76.42s
```

This run included the temporary measurement test (before adding the separate
chat probe). No application code or persistent test is part of this PR; the
exact temporary harness is preserved below for reproduction. After removing the
temporary tests, the documentation-only tree was checked again:

```text
1904 passed, 4 skipped, 36 deselected, 27 warnings in 53.08s
```

CI-equivalent local lint (black 23.12.1 / isort 5.13.2):

```text
black: 376 files would be left unchanged (includes temporary harness)
isort: passed (Skipped 3 files)
flake8 --select=E9,F63,F7,F82: 0
flake8 --select=F811,F841,F401: exit 1, 2 baseline findings
  tests/platform/test_catalog_quote_skus.py:246:5 F841 unused out1
  tests/platform/test_catalog_quote_skus.py:393:5 F401 unused _tool_quote_skus
```

**The full lint gate is NOT green.** These files are unchanged from the task's
baseline; fixing them would be unrelated code work in a documentation-only PR.
No production readiness claim is made. Owner review must see this existing CI
risk; it is not hidden by reporting only the first flake8 selector.

## Reproduction (offline only)

Extract the Python block below to
`tests/platform/test_concurrency_diagnostic_temp.py` in an isolated checkout
with the repo test dependencies. The existing `tests/conftest.py` installs fake
DB/config modules. `PYTHON_DOTENV_DISABLED=1` disables implicit dotenv loading;
no environment file must be sourced. A test DB URL is unnecessary because this
is the explicitly permitted fake-transport alternative, not a DB benchmark.

```bash
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=src TESTING=true AI_PROVIDER=grok
# Expected failure: historical async-loop-blocking control, run first.
DIAGNOSTIC_RED=1 python -m pytest tests/platform/test_concurrency_diagnostic_temp.py::test_measure -q -s
# Real checked-in route and capacity-1 control; no server is launched.
python -m pytest tests/platform/test_concurrency_diagnostic_temp.py -q -s
# Existing regression tests.
python -m pytest tests/platform/test_bff_event_loop.py tests/platform/test_bff_app.py -q
```

The forced limiter is restored in `finally`; the monkeypatch fixtures restore
all downstream fakes. Remove the temporary test after reproducing. Do not run
these commands against a service or substitute real transports/credentials.

### Exact diagnostic harness

```python
"""Temporary offline measurement; source preserved in the diagnostic document."""
import asyncio
import json
import math
import os
import threading
import time
from dataclasses import replace

import anyio.to_thread
import httpx
import pytest
from fastapi import FastAPI

import apps.api.v1 as v1
import depotru_tools.builtins as builtins
from apps.api.bff import create_app
from depotru_integrations.magento.client import MagentoConfig, MagentoRestClient
from depotru_tools.registry import get_default_registry, reset_default_registry


def percentile(values, q):
    return sorted(values)[math.ceil(len(values) * q) - 1]


@pytest.mark.asyncio
async def test_measure(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_KEYS", "synthetic:b2b,public:public")
    monkeypatch.setattr(
        MagentoConfig,
        "from_env",
        classmethod(lambda cls: cls("https://fake.invalid", "fake")),
    )

    def magento(*args, **kwargs):
        time.sleep(0.04)
        return []

    def j3(*args, **kwargs):
        time.sleep(0.08)
        return []

    monkeypatch.setattr(MagentoRestClient, "search_products", magento)
    monkeypatch.setattr(builtins, "_quote_search_j3", j3)
    reset_default_registry()
    registry = get_default_registry()
    original = registry.get("catalog.quote_search")
    lock = threading.Lock()
    active = peak = 0
    starts = {}

    def measured(ctx, params):
        nonlocal active, peak
        with lock:
            starts[params["query"]] = time.perf_counter()
            active += 1
            peak = max(peak, active)
        try:
            return original.handler(ctx, params)
        finally:
            with lock:
                active -= 1

    registry.register(replace(original, handler=measured))
    app = create_app()
    if os.getenv("DIAGNOSTIC_RED") == "1":
        app = FastAPI()

        @app.post("/v1/tools/call")
        async def historical(body: v1.ToolCallBody):
            return v1.call_tool(body, v1.Audience.PUBLIC)

    limiter = anyio.to_thread.current_default_thread_limiter()
    old_tokens = limiter.total_tokens
    rows = []
    try:
        for tokens in (old_tokens, 1):
            limiter.total_tokens = tokens
            for concurrency in (1, 3):
                latencies, queues, batches = [], [], []
                peak = 0
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://synthetic.invalid",
                ) as client:
                    # Warm the route/imports outside the timed samples.
                    await client.post(
                        "/v1/tools/call",
                        headers={"X-API-Key": "public"},
                        json={
                            "name": "catalog.quote_search",
                            "params": {"query": "warmup"},
                        },
                    )
                    peak = 0
                    for batch in range(20):
                        epoch = time.perf_counter()

                        async def request(i):
                            query = f"synthetic-{batch}-{i}"
                            response = await client.post(
                                "/v1/tools/call",
                                headers={"X-API-Key": "public"},
                                json={
                                    "name": "catalog.quote_search",
                                    "params": {"query": query},
                                },
                            )
                            ended = time.perf_counter()
                            assert response.status_code == 200
                            assert response.json()["result"]["status"] == "empty"
                            latencies.append((ended - epoch) * 1000)
                            queues.append((starts[query] - epoch) * 1000)

                        await asyncio.gather(*(request(i) for i in range(concurrency)))
                        batches.append((time.perf_counter() - epoch) * 1000)
                rows.append(
                    dict(
                        tokens=tokens,
                        concurrency=concurrency,
                        n=len(latencies),
                        p50_ms=round(percentile(latencies, 0.5), 3),
                        p95_ms=round(percentile(latencies, 0.95), 3),
                        queue_p95_ms=round(percentile(queues, 0.95), 3),
                        batch_p95_ms=round(percentile(batches, 0.95), 3),
                        peak=peak,
                    )
                )
                if tokens == old_tokens and concurrency == 3:
                    assert peak == 3, f"serialized: peak={peak}"
    finally:
        limiter.total_tokens = old_tokens
        reset_default_registry()
    for tokens in (old_tokens, 1):
        one, three = [r for r in rows if r["tokens"] == tokens]
        three["p50_ratio"] = round(three["p50_ms"] / one["p50_ms"], 3)
        three["p95_ratio"] = round(three["p95_ms"] / one["p95_ms"], 3)
    print("MEASUREMENTS=" + json.dumps(rows, sort_keys=True))


@pytest.mark.asyncio
async def test_chat_blocks_loop(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_KEYS", "synthetic:b2b,public:public")
    events = []

    def slow_chat(req):
        events.append("chat-enter")
        time.sleep(0.12)
        events.append("chat-exit")
        from modules.assistant.chat import ChatResponse

        return ChatResponse(reply="synthetic", session_id="synthetic", tools_used=[])

    monkeypatch.setattr(v1, "run_assistant_turn", slow_chat)
    import modules.assistant.logging as logging_module

    monkeypatch.setattr(logging_module, "log_assistant_turn", lambda **kwargs: None)
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://synthetic.invalid"
    ) as client:

        async def chat():
            response = await client.post(
                "/v1/assistant/chat",
                headers={"X-API-Key": "public"},
                json={"message": "synthetic"},
            )
            assert response.status_code == 200

        async def witness():
            await asyncio.sleep(0.02)
            events.append("witness")

        started = time.perf_counter()
        await asyncio.gather(witness(), chat())
    print("CHAT_EVENTS=" + json.dumps(events))
    print(f"CHAT_ELAPSED_MS={(time.perf_counter() - started) * 1000:.3f}")
    assert events == ["chat-enter", "chat-exit", "witness"]
```
