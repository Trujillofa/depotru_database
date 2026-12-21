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
    resolve_terceros_id,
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
            [{"terceros_id": 7710}],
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
            ],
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
    assert "NOT IN" in db.calls[1][0]
    assert db.calls[1][1] == (7710, "0020090002")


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
        include_summary = None

        def cartera_detail(self, terceros_id, *, now=None, include_summary=False):
            self.include_summary = include_summary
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
    erp = FakeErp()
    out = customer_ar_summary(
        ToolContext(audience=Audience.BI),
        {"terceros_id": "11460"},
        erp=erp,
        resolver=lambda value: (int(value), None),
    )
    assert out["ok"] is True
    assert out["status"] == "ok"
    assert out["terceros_id"] == "11460"
    assert out["company_name"] == "ACME"
    assert erp.include_summary is True


@pytest.mark.unit
def test_customer_orders_groups_documents():
    db = FakeDb(
        [
            [{"terceros_id": 7710}],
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
            ],
        ]
    )
    out = customer_orders(
        ToolContext(audience=Audience.BI),
        {"terceros_id": 7710, "limit": 10},
        db_factory=lambda: db,
    )
    assert out["ok"] is True
    assert out["orders"][0]["documento"] == "FED-50"
    assert "TOP 10" in db.calls[1][0]
    assert db.calls[1][1] == (7710,)


@pytest.mark.unit
def test_order_lookup_parses_documento():
    db = FakeDb(
        [
            [{"terceros_id": 7710}],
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
            ],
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
    assert db.calls[1][1] == (7710, "FED", "77")


@pytest.mark.unit
def test_bi_registry_call_order_lookup():
    reg = get_default_registry()

    class Stub:
        def execute_query(self, sql, params=None):
            if "AdmTerceros" in sql:
                return [{"terceros_id": 1}]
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


@pytest.mark.unit
def test_resolve_terceros_id_accepts_direct_id_and_identification():
    db_id = FakeDb([[{"terceros_id": 7710}]])
    assert resolve_terceros_id(7710, db=db_id) == (7710, None)
    assert len(db_id.calls) == 1

    db_ident = FakeDb([[], [{"terceros_id": 7710}]])
    assert resolve_terceros_id("12124183", db=db_ident) == (7710, None)
    assert db_ident.calls[1][1] == ("12124183",)

    db_dots = FakeDb([[{"terceros_id": 44978}]])
    assert resolve_terceros_id("83.224.386", db=db_dots) == (44978, None)
    assert db_dots.calls[0][1] == ("83224386",)


@pytest.mark.unit
def test_resolve_terceros_id_fails_closed():
    db_missing = FakeDb([[], []])
    assert resolve_terceros_id("99999999", db=db_missing) == (
        None,
        "customer_not_found",
    )

    db_ambiguous = FakeDb([[], [{"terceros_id": 36503}, {"terceros_id": 44978}]])
    assert resolve_terceros_id("83224386", db=db_ambiguous) == (
        None,
        "customer_ambiguous",
    )

    db_invalid = FakeDb([])
    for bad in ("", "abc", 0, True, None):
        assert resolve_terceros_id(bad, db=db_invalid) == (
            None,
            "terceros_id_invalid",
        )
    assert db_invalid.calls == []


@pytest.mark.unit
def test_customer_ar_summary_resolves_identification(monkeypatch):
    class FakeErp:
        seen = None

        def cartera_detail(self, terceros_id, *, now=None, include_summary=False):
            self.seen = terceros_id
            self.seen_include_summary = include_summary
            return {
                "header": {
                    "terceros_id": terceros_id,
                    "identificacion": "12124183",
                    "nombres": "FREDI TRUJILLO CULMA",
                    "ciudad": "NEIVA",
                    "cupo": Decimal("1000000.0000"),
                },
                "documents": [],
            }

    monkeypatch.setenv("B2B_ERP_MODE", "j3")
    db = FakeDb([[], [{"terceros_id": 7710}]])
    erp = FakeErp()
    out = customer_ar_summary(
        ToolContext(audience=Audience.BI),
        {"terceros_id": "12124183"},
        erp=erp,
        db_factory=lambda: db,
    )
    assert out["ok"] is True
    assert out["terceros_id"] == "7710"
    assert out["identificacion"] == "12124183"
    assert erp.seen == 7710
    assert erp.seen_include_summary is True
    assert db.calls[1][1] == ("12124183",)


@pytest.mark.unit
def test_bi_erp_tools_resolve_identification_reference():
    ident = "12124183"
    db_price = FakeDb([[], [{"terceros_id": 7710}], []])
    price = customer_last_price(
        ToolContext(audience=Audience.BI),
        {"terceros_id": ident, "sku": "0020090002"},
        db_factory=lambda: db_price,
    )
    assert price["ok"] is True
    assert price["terceros_id"] == "7710"
    assert db_price.calls[2][1] == (7710, "0020090002")

    db_orders = FakeDb(
        [
            [],
            [{"terceros_id": 7710}],
            [
                {
                    "documentos_codigo": "FED",
                    "numero_documento": "50",
                    "line_count": 1,
                }
            ],
        ]
    )
    orders = customer_orders(
        ToolContext(audience=Audience.BI),
        {"terceros_id": ident},
        db_factory=lambda: db_orders,
    )
    assert orders["ok"] is True
    assert orders["terceros_id"] == "7710"
    assert db_orders.calls[2][1] == (7710,)

    db_lookup = FakeDb(
        [
            [],
            [{"terceros_id": 7710}],
            [
                {
                    "sku": "A1",
                    "name": "Item",
                    "cantidad": Decimal("1"),
                    "total_sin_iva": Decimal("1000.00"),
                    "total_mas_iva": Decimal("1190.00"),
                }
            ],
        ]
    )
    lookup = order_lookup(
        ToolContext(audience=Audience.BI),
        {"terceros_id": ident, "documento": "FED-77"},
        db_factory=lambda: db_lookup,
    )
    assert lookup["found"] is True
    assert lookup["terceros_id"] == "7710"
    assert db_lookup.calls[2][1] == (7710, "FED", "77")
