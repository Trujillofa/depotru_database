"""BI_INTERNAL ERP tools for DT Inbox (last price, AR, orders)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from depotru_kernel.auth import Audience, ToolScope
from depotru_tools.bi_erp import (
    customer_ar_summary,
    customer_last_price,
    customer_orders,
    order_lookup,
)
from depotru_tools.registry import (
    ToolContext,
    ToolPermissionError,
    get_default_registry,
    reset_default_registry,
)


class FakeDb:
    def __init__(self, queues: list) -> None:
        self.calls: list[tuple[str, Any]] = []
        self._queues = list(queues)

    def execute_query(self, sql: str, params: Any = None) -> list:
        self.calls.append((" ".join(sql.split()), params))
        if not self._queues:
            return []
        return self._queues.pop(0)


@pytest.fixture(autouse=True)
def _fresh_registry():
    reset_default_registry()
    yield
    reset_default_registry()


@pytest.mark.unit
def test_bi_tools_registered_for_bi_not_sales_or_public():
    reg = get_default_registry()
    bi = {t["name"] for t in reg.list_tools(audience=Audience.BI)}
    sales = {t["name"] for t in reg.list_tools(audience=Audience.SALES)}
    public = {t["name"] for t in reg.list_tools(audience=Audience.PUBLIC)}
    for name in (
        "bi.customer_last_price",
        "bi.customer_ar_summary",
        "bi.customer_orders",
        "bi.order_lookup",
    ):
        assert name in bi
        assert name not in sales
        assert name not in public
        assert reg.get(name).scope == ToolScope.BI_INTERNAL


@pytest.mark.unit
@pytest.mark.parametrize("audience", [Audience.PUBLIC, Audience.SALES])
def test_catalog_cannot_call_bi_tools(audience):
    reg = get_default_registry()
    with pytest.raises(ToolPermissionError):
        reg.call(
            "bi.customer_orders",
            {"terceros_id": 1},
            context=ToolContext(audience=audience),
        )


@pytest.mark.unit
def test_customer_last_price_ok():
    db = FakeDb(
        [
            [
                {
                    "sku": "0020090002",
                    "name": "CEMENTO",
                    "fecha": date(2026, 11, 1),
                    "documentos_codigo": "FED",
                    "numero_documento": "100",
                    "cantidad": Decimal("2"),
                    "total_sin_iva": Decimal("20000.00"),
                    "unit_price_net": Decimal("10000.0000"),
                }
            ]
        ]
    )
    out = customer_last_price(
        ToolContext(audience=Audience.BI),
        {"terceros_id": 7710, "sku": "0020090002"},
        db_factory=lambda: db,
    )
    assert out["ok"] is True
    assert out["count"] == 1
    assert out["latest"]["documento"] == "FED-100"
    assert out["latest"]["unit_price_net"] == "10000.0000"
    assert "NOT IN" in db.calls[0][0]
    assert db.calls[0][1] == (7710, "0020090002")


@pytest.mark.unit
def test_customer_last_price_requires_product():
    out = customer_last_price(
        ToolContext(audience=Audience.BI),
        {"terceros_id": 7710},
        db_factory=lambda: FakeDb([]),
    )
    assert out["ok"] is False
    assert out["reason"] == "producto_required"


@pytest.mark.unit
def test_customer_ar_summary_wraps_cartera(monkeypatch):
    class FakeErp:
        def cartera_detail(self, terceros_id, *, now=None):
            return {
                "header": {
                    "terceros_id": terceros_id,
                    "identificacion": "900",
                    "nombres": "ACME",
                    "ciudad": "NEIVA",
                    "cupo": Decimal("1000.00"),
                },
                "documents": [],
            }

    monkeypatch.setenv("B2B_ERP_MODE", "j3")
    out = customer_ar_summary(
        ToolContext(audience=Audience.BI),
        {"terceros_id": "11460"},
        erp=FakeErp(),
    )
    assert out["ok"] is True
    assert out["status"] == "ok"
    assert out["terceros_id"] == "11460"
    assert out["company_name"] == "ACME"


@pytest.mark.unit
def test_customer_orders_groups_documents():
    db = FakeDb(
        [
            [
                {
                    "documentos_codigo": "FED",
                    "numero_documento": "50",
                    "fecha": date(2026, 12, 1),
                    "customer_name": "ACME",
                    "line_count": 2,
                    "total_sin_iva": Decimal("50000.00"),
                    "total_mas_iva": Decimal("59500.00"),
                    "vendedor_codigo": "095",
                }
            ]
        ]
    )
    out = customer_orders(
        ToolContext(audience=Audience.BI),
        {"terceros_id": 7710, "limit": 10},
        db_factory=lambda: db,
    )
    assert out["ok"] is True
    assert out["orders"][0]["documento"] == "FED-50"
    assert "TOP 10" in db.calls[0][0]


@pytest.mark.unit
def test_order_lookup_parses_documento():
    db = FakeDb(
        [
            [
                {
                    "sku": "A1",
                    "name": "Item",
                    "cantidad": Decimal("1"),
                    "total_sin_iva": Decimal("1000.00"),
                    "total_mas_iva": Decimal("1190.00"),
                    "fecha": date(2026, 12, 1),
                    "almacen_codigo": "ALM",
                    "vendedor_codigo": "095",
                    "customer_name": "ACME",
                    "documentos_codigo": "FED",
                    "numero_documento": "77",
                }
            ]
        ]
    )
    out = order_lookup(
        ToolContext(audience=Audience.BI),
        {"terceros_id": 7710, "documento": "FED-77"},
        db_factory=lambda: db,
    )
    assert out["found"] is True
    assert out["documento"] == "FED-77"
    assert out["count"] == 1
    assert out["total_sin_iva"] == "1000.00"
    assert db.calls[0][1] == (7710, "FED", "77")


@pytest.mark.unit
def test_bi_registry_call_order_lookup():
    reg = get_default_registry()

    class Stub:
        def execute_query(self, sql, params=None):
            return []

    import depotru_tools.bi_erp as bi_erp

    original = bi_erp._get_db
    bi_erp._get_db = lambda: Stub()  # type: ignore[assignment]
    try:
        out = reg.call(
            "bi.order_lookup",
            {"terceros_id": 1, "documento": "FED-1"},
            context=ToolContext(audience=Audience.BI),
        )
        assert out["ok"] is True
        assert out["found"] is False
    finally:
        bi_erp._get_db = original  # type: ignore[assignment]
