"""BFF-LATENCIA: chat must not starve /v1/tools/call on the event loop.

``/v1/assistant/chat`` used to be an ``async def`` that ran the blocking
assistant turn (deterministic routing, optional synchronous LLM call, JSONL
logging) directly on the single worker's event loop. While a chat turn ran,
every concurrent tool request — and its own 8 s client budget — waited for the
loop. The fix makes the endpoint a plain ``def`` so FastAPI runs the whole
turn in the worker threadpool.

The first test is the RED-first regression: with the async endpoint the order
is ``chat-enter, chat-exit, witness`` (the loop was frozen); offloaded, the
early witness coroutine fires while the chat turn is still sleeping.

The second test is the acceptance measurement: three concurrent
``catalog.quote_search`` calls with a simultaneous chat stream, timed from a
shared batch epoch, asserting no loop starvation, preserved handler overlap
and a bounded 3/1 p95 ratio.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import threading
import time
from dataclasses import replace

import httpx
import pytest

import apps.api.v1 as v1
import depotru_tools.builtins as builtins
from apps.api.bff import create_app
from depotru_integrations.magento.client import MagentoConfig, MagentoRestClient
from depotru_tools.latency import reset_latency_recorder
from depotru_tools.registry import get_default_registry, reset_default_registry
from modules.assistant.chat import ChatResponse

PLATFORM_KEYS = "ops:service,pub:public,store:b2b"
TOOLS_HEADERS = {"X-API-Key": "pub"}
CHAT_HEADERS = {"X-API-Key": "pub"}
METRICS_HEADERS = {"X-API-Key": "ops"}

CHAT_BLOCK_SECONDS = 0.2
WITNESS_WAKE_SECONDS = 0.05

# The acceptance criterion in the #129 diagnosis asks for >= 100 independent
# batches per case; CI keeps the same shape at a cheaper sample size. Override
# with ``BFF_LATENCIA_BATCHES=100`` to reproduce the published measurement.
BATCHES = int(os.environ.get("BFF_LATENCIA_BATCHES") or 24)


def _synthetic_chat(seconds: float, events: list[str] | None = None):
    def chat(_req: v1.ChatRequest) -> ChatResponse:
        if events is not None:
            events.append("chat-enter")
        time.sleep(seconds)
        if events is not None:
            events.append("chat-exit")
        return ChatResponse(reply="synthetic", session_id="synthetic")

    return chat


def _silence_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    import modules.assistant.logging as logging_module

    monkeypatch.setattr(logging_module, "log_assistant_turn", lambda **kwargs: None)


@pytest.mark.asyncio
async def test_chat_turn_no_longer_blocks_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PLATFORM_API_KEYS", PLATFORM_KEYS)
    events: list[str] = []
    monkeypatch.setattr(
        v1, "run_assistant_turn", _synthetic_chat(CHAT_BLOCK_SECONDS, events)
    )
    _silence_logging(monkeypatch)
    app = create_app()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://synthetic.invalid"
    ) as client:

        async def chat() -> None:
            response = await client.post(
                "/v1/assistant/chat",
                headers=CHAT_HEADERS,
                json={"message": "synthetic"},
            )
            assert response.status_code == 200, response.text

        async def witness() -> None:
            await asyncio.sleep(WITNESS_WAKE_SECONDS)
            events.append("witness")

        await asyncio.gather(witness(), chat())

    assert events == [
        "chat-enter",
        "witness",
        "chat-exit",
    ], "the chat turn blocked the event loop: " + json.dumps(events)


def _percentile(values: list[float], q: float) -> float:
    return sorted(values)[math.ceil(len(values) * q) - 1]


def _p95(values: list[float]) -> float:
    return round(_percentile(values, 0.95), 3)


@pytest.mark.asyncio
async def test_three_concurrent_quotes_with_simultaneous_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PLATFORM_API_KEYS", PLATFORM_KEYS)
    # Fixed-latency fake downstreams: Magento 40 ms + J3 80 ms, the same
    # synthetic profile the #129 harness used. Nothing leaves the process.
    monkeypatch.setattr(
        MagentoConfig,
        "from_env",
        classmethod(lambda cls: MagentoConfig("https://fake.invalid", "fake")),
    )

    def magento(self, query, *, page_size=5, exact_prices=False, timeout_sec=None):
        time.sleep(0.04)
        return []

    def j3(query, limit=6, *, deadline=None):
        time.sleep(0.08)
        return []

    monkeypatch.setattr(MagentoRestClient, "search_products", magento)
    monkeypatch.setattr(builtins, "_quote_search_j3", j3)
    monkeypatch.setattr(v1, "run_assistant_turn", _synthetic_chat(0.5))
    _silence_logging(monkeypatch)

    reset_default_registry()
    registry = get_default_registry()
    original = registry.get("catalog.quote_search")
    lock = threading.Lock()
    state = {"active": 0, "peak": 0}
    starts: dict[str, float] = {}

    def measured(ctx, params):
        with lock:
            starts[params["query"]] = time.perf_counter()
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        try:
            return original.handler(ctx, params)
        finally:
            with lock:
                state["active"] -= 1

    registry.register(replace(original, handler=measured))
    reset_latency_recorder()
    app = create_app()

    failures = {"http_error": 0, "bad_status": 0}

    async def run_batches(client, concurrency: int, batches: int):
        latencies: list[float] = []
        for batch in range(batches):
            epoch = time.perf_counter()

            async def request(index: int) -> None:
                query = f"synthetic-{batch}-{index}"
                response = await client.post(
                    "/v1/tools/call",
                    headers=TOOLS_HEADERS,
                    json={"name": "catalog.quote_search", "params": {"query": query}},
                )
                ended = time.perf_counter()
                if response.status_code != 200:
                    failures["http_error"] += 1
                    return
                payload = response.json()["result"]
                if payload["status"] != "empty":
                    failures["bad_status"] += 1
                    return
                latencies.append((ended - epoch) * 1000.0)

            await asyncio.gather(*(request(i) for i in range(concurrency)))
        return latencies

    lag_samples: list[float] = []

    async def loop_lag(stop: asyncio.Event) -> None:
        interval = 0.01
        while not stop.is_set():
            started = time.perf_counter()
            await asyncio.sleep(interval)
            lag_samples.append(
                max(0.0, (time.perf_counter() - started - interval) * 1000.0)
            )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://synthetic.invalid"
    ) as client:
        # Warm imports/route/routing outside the timed samples.
        await client.post(
            "/v1/tools/call",
            headers=TOOLS_HEADERS,
            json={"name": "catalog.quote_search", "params": {"query": "warmup"}},
        )
        baseline = await run_batches(client, 1, BATCHES)
        state["peak"] = 0

        stop = asyncio.Event()
        sampler = asyncio.create_task(loop_lag(stop))
        chats_done = 0
        chat_rounds = max(3, BATCHES // 5)

        async def chat_stream(rounds: int) -> None:
            nonlocal chats_done
            for _ in range(rounds):
                response = await client.post(
                    "/v1/assistant/chat",
                    headers=CHAT_HEADERS,
                    json={"message": "synthetic"},
                )
                assert response.status_code == 200, response.text
                chats_done += 1

        chat_task = asyncio.create_task(chat_stream(chat_rounds))
        mixed = await run_batches(client, 3, BATCHES)
        await chat_task
        stop.set()
        await sampler
        peak = state["peak"]
        metrics = await client.get("/v1/metrics/latency", headers=METRICS_HEADERS)

    assert metrics.status_code == 200, metrics.text
    stages = metrics.json()["latency"]["stages"]
    counters = metrics.json()["latency"]["counters"]

    baseline_p95 = _p95(baseline)
    mixed_p95 = _p95(mixed)
    ratio = mixed_p95 / baseline_p95 if baseline_p95 else float("inf")
    measurements = {
        "config": {
            "batches": BATCHES,
            "concurrency": 3,
            "magento_ms": 40,
            "j3_ms": 80,
            "chat_ms": 500,
            "state": "warm (one untimed warmup request before the baseline)",
        },
        "baseline": {
            "n": len(baseline),
            "p50_ms": _percentile(baseline, 0.5),
            "p95_ms": baseline_p95,
        },
        "mixed": {
            "n": len(mixed),
            "p50_ms": _percentile(mixed, 0.5),
            "p95_ms": mixed_p95,
        },
        "ratio_p95": round(ratio, 3),
        "peak_handlers": peak,
        "chats": chats_done,
        "failures": dict(failures),
        "loop_lag_ms": {
            "p95": _p95(lag_samples),
            "max": round(max(lag_samples), 3),
        },
        "stages": {
            name: {
                "count": value["count"],
                "p95_ms": value["p95_ms"],
            }
            for name, value in stages.items()
        },
        "admission_p95_ms": stages.get("tools.admission", {}).get("p95_ms"),
        "deadline_exceeded": counters.get("quote_search.deadline_exceeded", 0),
    }
    print("LATENCY_MEASUREMENTS=" + json.dumps(measurements, sort_keys=True))

    assert chats_done == chat_rounds
    assert failures == {"http_error": 0, "bad_status": 0}
    # Three handlers overlapped while the chat turns were running: the fix did
    # not buy loop fairness by serializing tools.
    assert peak == 3, f"quote handlers did not overlap under chat traffic: {peak}"
    # Scheduling gate from the #129 diagnosis: 3/1 p95 ratio <= 1.25, with a
    # small absolute allowance for CI jitter.
    assert mixed_p95 <= baseline_p95 * 1.25 + 25, measurements
    # A 0.5 s synchronous turn on the loop showed >= 400 ms of scheduler lag in
    # the RED control; offloaded turns leave the loop responsive.
    assert max(lag_samples) < 300, measurements
    # Stage attribution is live on the same requests, without PII labels.
    for stage in (
        "quote_search.magento",
        "quote_search.j3",
        "tools.admission",
        "http.tools_call",
        "http.assistant_chat",
    ):
        assert stage in stages, f"missing {stage}: {sorted(stages)}"
    assert "invalid" not in stages, sorted(stages)
    assert all("synthetic" not in label for label in stages)
    assert counters["quote_search.calls"] >= BATCHES * 3 + 1
    assert counters.get("quote_search.deadline_exceeded", 0) == 0
