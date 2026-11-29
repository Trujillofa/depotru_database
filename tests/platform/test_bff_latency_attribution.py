"""BFF-LATENCIA: per-stage attribution and per-call deadlines.

Covers:
- ``catalog.quote_search`` records Magento / J3 connect / J3 query / build
  durations and stage counters without labelling anything with request data.
- A per-call deadline stops the optional Magento enrichment from eating the
  J3 authority lookup's budget, and refuses to start work that cannot finish
  inside the caller's 8 s window instead of returning a false ``empty``.
- ``GET /v1/metrics/latency`` exposes aggregates to service/admin keys only.
"""

from __future__ import annotations

import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

# Import the J3 SQL builder chain at module level (as
# tests/platform/test_catalog_quote_search.py does): it binds the REAL
# ``Database`` class before the per-test fake replaces
# ``business_analyzer.core.database.Database``. A lazy first import inside the
# handler would bind the fake and ``qualified_j3_table`` would die on
# ``validate_sql_identifier``.
import business_analyzer.core.j3system_website_stock  # noqa: F401
import depotru_tools.builtins as builtins
from apps.api.bff import create_app
from depotru_integrations.magento.client import MagentoConfig, MagentoRestClient
from depotru_kernel.auth import Audience
from depotru_tools.latency import (
    Deadline,
    DeadlineExceeded,
    get_latency_recorder,
    make_deadline,
    reset_latency_recorder,
)
from depotru_tools.quote_cache import QuoteSkuCache
from depotru_tools.registry import ToolContext

J3_ROW = {
    "sku": "SKU1",
    "name": "J3 NAME",
    "price": Decimal("100.0000"),
    "iva_rate": Decimal("19.000"),
    "line_id": 1,
    "website_qty": Decimal("3.0000"),
}


def _magento_config(monkeypatch: pytest.MonkeyPatch, search) -> None:
    monkeypatch.setattr(
        MagentoConfig,
        "from_env",
        classmethod(lambda cls: MagentoConfig("https://fake.invalid", "fake")),
    )
    monkeypatch.setattr(MagentoRestClient, "search_products", search)


class _TimedDB:
    """Fake J3 connection that takes measurable connect and query time."""

    query_seconds = 0.02

    def __init__(self, suppress_error_details=False):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute_query(self, sql, params):
        assert "J3SALES" in sql or "SELECT" in sql.upper()
        time.sleep(self.query_seconds)
        return [dict(J3_ROW)]


@pytest.fixture(autouse=True)
def _fresh_recorder():
    reset_latency_recorder()
    yield
    reset_latency_recorder()


@pytest.mark.unit
def test_quote_search_records_per_stage_attribution(monkeypatch: pytest.MonkeyPatch):
    calls: dict[str, object] = {}

    def fake_magento(self, query, *, page_size=5, exact_prices=False, timeout_sec=None):
        calls["timeout_sec"] = timeout_sec
        time.sleep(0.03)
        return [
            {
                "sku": "SKU1",
                "name": "MAGENTO NAME",
                "price": Decimal("999.99"),
                "product_url": "https://fake.invalid/p.html",
            }
        ]

    _magento_config(monkeypatch, fake_magento)
    monkeypatch.setattr("business_analyzer.core.database.Database", _TimedDB)

    ctx = ToolContext(
        audience=Audience.PUBLIC, deadline=make_deadline("catalog.quote_search")
    )
    out = builtins._tool_quote_search(ctx, {"query": "cemento gris"})

    assert out["status"] == "ok"
    assert out["products"][0]["price"] == "100.0000"  # J3 stays the authority
    # The optional enrichment was bounded by the call deadline, not the
    # client-wide 30 s Magento timeout.
    assert calls["timeout_sec"] is not None
    assert 0 < float(calls["timeout_sec"]) <= 2.0

    snapshot = get_latency_recorder().snapshot()
    stages = snapshot["stages"]
    counters = snapshot["counters"]
    for stage in (
        "quote_search.magento",
        "quote_search.j3",
        "j3.connect",
        "j3.query",
        "quote_search.build",
    ):
        assert stage in stages, f"missing stage {stage}: {sorted(stages)}"
    assert stages["quote_search.magento"]["p50_ms"] >= 25
    assert stages["j3.query"]["p50_ms"] >= 15
    assert counters["quote_search.calls"] == 1
    assert counters["j3.statements"] == 1
    assert counters["quote_search.ok"] == 1
    # No stage label may embed the query text.
    assert all("cemento" not in label for label in stages)


@pytest.mark.unit
def test_expired_deadline_refuses_j3_instead_of_answering_empty(
    monkeypatch: pytest.MonkeyPatch,
):
    def fake_magento(self, query, *, page_size=5, exact_prices=False, timeout_sec=None):
        raise AssertionError("Magento must not run once the budget is gone")

    _magento_config(monkeypatch, fake_magento)

    class _ForbiddenDB:
        def __init__(self, suppress_error_details=False):
            pass

        def __enter__(self):
            raise AssertionError("J3 must not start without budget")

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("business_analyzer.core.database.Database", _ForbiddenDB)

    expired = Deadline(expires_at=time.perf_counter() - 0.01, budget_sec=1.0)
    out = builtins._tool_quote_search(
        ToolContext(audience=Audience.PUBLIC, deadline=expired), {"query": "cemento"}
    )

    assert out["status"] == "error"
    assert out["reason"] == "deadline_exceeded"
    counters = get_latency_recorder().snapshot()["counters"]
    assert counters["quote_search.deadline_exceeded"] == 1
    assert counters.get("j3.statements", 0) == 0


@pytest.mark.unit
def test_magento_enrichment_yields_to_j3_when_budget_is_short(
    monkeypatch: pytest.MonkeyPatch,
):
    # A reserve larger than the whole budget leaves Magento exactly zero,
    # while J3 (the price/IVA/stock authority) still answers.
    monkeypatch.setenv("BFF_J3_RESERVE_SEC", "30")

    def fake_magento(self, query, *, page_size=5, exact_prices=False, timeout_sec=None):
        raise AssertionError("optional enrichment must be skipped, not truncated")

    _magento_config(monkeypatch, fake_magento)
    monkeypatch.setattr("business_analyzer.core.database.Database", _TimedDB)

    ctx = ToolContext(
        audience=Audience.PUBLIC, deadline=make_deadline("catalog.quote_search")
    )
    out = builtins._tool_quote_search(ctx, {"query": "cemento"})

    assert out["status"] == "ok"
    assert out["source"] == "j3"
    counters = get_latency_recorder().snapshot()["counters"]
    assert counters["quote_search.magento_skipped_deadline"] == 1


@pytest.mark.unit
def test_j3_token_fallback_is_not_started_without_budget(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("BFF_J3_MIN_BUDGET_SEC", "0.5")
    calls: list[str] = []

    def fake_rows(sql, params, *, limit):
        calls.append(sql)
        time.sleep(1.2)
        return []

    monkeypatch.setattr(builtins, "_quote_search_j3_rows", fake_rows)
    monkeypatch.setattr(MagentoConfig, "from_env", classmethod(lambda cls: None))

    deadline = Deadline(expires_at=time.perf_counter() + 1.5, budget_sec=1.5)
    out = builtins._tool_quote_search(
        # Two tokens: the phrase attempt runs, then the fallback needs budget.
        ToolContext(audience=Audience.PUBLIC, deadline=deadline),
        {"query": "cemento gris"},
    )

    assert out["status"] == "error"
    assert out["reason"] == "deadline_exceeded"
    assert len(calls) == 1  # phrase only; the fallback was refused, not answered
    counters = get_latency_recorder().snapshot()["counters"]
    assert counters["j3.fallback_skipped_deadline"] == 1


@pytest.mark.unit
def test_quote_skus_deadline_exceeded_without_touching_db(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("QUOTE_SKU_CACHE_TTL_SECONDS", "0")

    class _ForbiddenDB:
        def __init__(self, suppress_error_details=False):
            pass

        def __enter__(self):
            raise AssertionError("J3 must not start without budget")

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("business_analyzer.core.database.Database", _ForbiddenDB)
    expired = Deadline(expires_at=time.perf_counter() - 0.01, budget_sec=1.0)

    out = builtins._tool_quote_skus(
        ToolContext(audience=Audience.PUBLIC, deadline=expired),
        {"skus": ["SKU1"]},
    )

    assert out["status"] == "error"
    assert out["reason"] == "deadline_exceeded"


@pytest.mark.unit
def test_sku_flight_waiter_respects_its_budget():
    cache = QuoteSkuCache(ttl_seconds=60)
    release = []

    def slow_compute(key: str):
        time.sleep(0.4)
        release.append(key)
        return [{"sku": key}]

    import threading

    owner = threading.Thread(target=lambda: cache.resolve("sku1", slow_compute))
    owner.start()
    time.sleep(0.05)
    started = time.perf_counter()
    with pytest.raises(DeadlineExceeded):
        cache.resolve("sku1", slow_compute, wait_timeout=0.05)
    assert time.perf_counter() - started < 0.35
    owner.join()
    assert release == ["sku1"]
    # The owner's result is still cached for the next caller.
    assert cache.resolve("sku1", slow_compute) == [{"sku": "sku1"}]


@pytest.mark.unit
def test_unknown_paths_collapse_into_one_bounded_label(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("PLATFORM_API_KEYS", "ops:service,pub:public,store:b2b")
    client = TestClient(create_app())

    for _ in range(3):
        client.get("/v1/nope")
        client.get("/robots.txt")

    snapshot = get_latency_recorder().snapshot()
    assert set(snapshot["stages"]) == {"http.other"}
    assert snapshot["stages"]["http.other"]["count"] == 6
    assert all(
        "nope" not in label and "robots" not in label for label in snapshot["stages"]
    )


@pytest.mark.unit
def test_latency_metrics_endpoint_is_service_only(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLATFORM_API_KEYS", "ops:service,store:b2b,pub:public")
    client = TestClient(create_app())

    ok = client.get("/v1/metrics/latency", headers={"X-API-Key": "ops"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["audience"] == "service"
    assert "stages" in body["latency"]
    assert body["deadlines"]["tools"] == ["catalog.quote_search", "catalog.quote_skus"]

    for key in ("store", "pub"):
        denied = client.get("/v1/metrics/latency", headers={"X-API-Key": key})
        assert denied.status_code == 403, denied.text
