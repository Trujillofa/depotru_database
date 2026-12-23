"""R23 — read-only cartera display contract (admin sees all, member own).

Unit contract for ``b2b.cartera_detail`` / ``b2b.cartera_summary``:
fail-closed ERP boundary, decimal-safe amounts, whitelist shaping with
no phone/cost leakage, and buckets that agree with the J3 due dates at
the injected ``now``.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from depotru_kernel.auth import Audience, ToolScope, scopes_for_audience
from depotru_tools.registry import (
    ToolContext,
    ToolPermissionError,
    get_default_registry,
    reset_default_registry,
)
from modules.b2b.cartera import (
    SUMMARY_MAX_ROWS_CAP,
    J3CarteraClient,
    cartera_detail_response,
    cartera_summary_response,
)


class FakeDb:
    """execute_query(sql, params) -> queued rows; records every call."""

    def __init__(self, queues: list) -> None:
        self.calls: list[str] = []
        self.params: list[Any] = []
        self._queues = list(queues)

    def execute_query(self, sql: str, params: Any = None) -> list:
        self.calls.append(" ".join(sql.split()))
        self.params.append(params)
        if not self._queues:
            return []
        item = self._queues.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


HEADER = {
    "terceros_id": 11460,
    "identificacion": "900123456",
    "identificacion_dv": "1",
    "nombres": "EMPRESA PRUEBA SAS",
    "ciudad": "NEIVA",
    "cupo": Decimal("5000000.0000"),
}


def doc_row(saldo, *, codigo="FED", num="1", fecha=(2026, 10, 5), vence=(2026, 11, 5)):
    return {
        "documentos_codigo": codigo,
        "numero_factura": num,
        "fecha": date(*fecha),
        "fecha_vence": date(*vence),
        "valor": saldo,
        "saldo": saldo,
    }


NOW = datetime(2026, 11, 4, 10, 0, 0)


def round_tripped(payload: dict) -> dict:
    return json.loads(json.dumps(payload, default=str))


def assert_decimal_safe(payload: Any, path: str = "") -> None:
    if isinstance(payload, bool):
        pytest.fail(f"boolean leaked at {path}")
    if isinstance(payload, float):
        pytest.fail(f"float amount leaked at {path}")
    if isinstance(payload, dict):
        for key, value in payload.items():
            assert_decimal_safe(value, f"{path}.{key}")
    elif isinstance(payload, list):
        for index, value in enumerate(payload):
            assert_decimal_safe(value, f"{path}[{index}]")


def ok_client(monkeypatch, queues: list):
    monkeypatch.setenv("B2B_ERP_MODE", "j3")
    db = FakeDb(queues)
    return J3CarteraClient(db_factory=lambda: db), db


# ---------------------------------------------------------------------------
# detail
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_detail_ok_amounts_and_buckets(monkeypatch):
    docs = [
        doc_row(Decimal("100000.00")),
        doc_row(Decimal("250000.00"), num="2", vence=(2026, 10, 20)),  # 1-30
        doc_row(Decimal("50000.00"), num="3", vence=(2026, 9, 20)),  # 31-60
        doc_row(
            Decimal("1000.00"), num="4", fecha=(2026, 10, 1), vence=(2026, 10, 10)
        ),  # 1-30
        doc_row(Decimal("7000.00"), num="5", vence=(2025, 1, 1)),  # >360
    ]
    client, _db = ok_client(monkeypatch, [[HEADER], docs])
    resp = cartera_detail_response("11460", client, now=NOW)
    assert resp["status"] == "ok"
    assert resp["currency"] == "COP"
    assert resp["as_of"] == "2026-11-04"
    assert resp["terceros_id"] == "11460"
    assert resp["company_name"] == "EMPRESA PRUEBA SAS"
    assert resp["cupo_total"] == "5000000.0000"
    assert resp["open_total"] == "408000.00"
    assert resp["buckets"]["corriente"] == "100000.00"
    assert resp["buckets"]["vencido_30"] == "251000.00"
    assert resp["buckets"]["vencido_60"] == "50000.00"
    assert resp["buckets"]["vencido_superior"] == "7000.00"
    assert resp["document_count"] == 5
    assert (
        resp["documents"][0]["saldo"] == "100000.00"
    )  # fixture order (SQL sorts live)
    assert resp["documents"][0]["fecha_vence"] == "2026-11-05"
    safe = round_tripped(resp)
    assert_decimal_safe(safe)


@pytest.mark.unit
def test_detail_includes_document_metrics_and_summary_report(monkeypatch):
    docs = [
        doc_row(
            Decimal("100000.00"),
            fecha=(2026, 10, 5),
            vence=(2026, 11, 5),
        ),
        doc_row(
            Decimal("250000.00"),
            num="2",
            fecha=(2026, 10, 1),
            vence=(2026, 11, 16),
        ),
        doc_row(
            Decimal("50000.00"),
            num="3",
            fecha=(2026, 9, 1),
            vence=(2026, 9, 19),
        ),
    ]
    sales = [
        {
            "credit_sales_365": Decimal("800000.00"),
            "total_sales_365": Decimal("950000.00"),
            "credit_invoice_count_365": 2,
            "invoice_count_365": 3,
        }
    ]
    client, db = ok_client(monkeypatch, [[HEADER], docs, sales])
    resp = cartera_detail_response("11460", client, now=NOW, include_summary=True)

    first, second, third = resp["documents"]
    assert first["dias_credito"] == 31
    assert first["dias_vencido"] == 0
    assert first["estado"] == "corriente"
    assert first["bucket"] == "corriente"
    assert second["dias_credito"] == 46
    assert second["estado"] == "corriente"
    assert third["dias_credito"] == 18
    assert third["dias_vencido"] == 46
    assert third["estado"] == "vencida"
    assert third["bucket"] == "vencido_60"

    summary = resp["summary"]
    assert summary["document_count"] == 3
    assert summary["overdue_document_count"] == 1
    assert summary["current_document_count"] == 2
    assert summary["total_facturado"] == "400000.00"
    assert summary["open_total"] == "400000.00"
    assert summary["overdue_total"] == "50000.00"
    assert summary["current_total"] == "350000.00"
    assert summary["overdue_pct"] == "12.50"
    assert summary["cupo_total"] == "5000000.0000"
    assert summary["cupo_disponible"] == "4600000.0000"
    assert summary["cupo_estado"] == "dentro_cupo"
    assert summary["utilizacion_cupo_pct"] == "8.00"
    assert summary["dias_credito_promedio"] == "38.75"
    assert summary["dias_mora_promedio"] == "46.00"
    assert summary["dias_mora_max"] == 46
    assert summary["rotacion_credito"] == "2.00"
    assert summary["dias_rotacion_credito"] == "182.50"
    assert summary["ventas_credito_365"] == "800000.00"
    assert summary["ventas_totales_365"] == "950000.00"
    assert summary["facturas_credito_365"] == 2
    assert summary["notas_credito_count"] == 0
    assert summary["notas_credito_total"] == "0.00"
    assert summary["saldo_neto"] == "400000.00"
    assert "v_banco_facturas" in db.calls[2]
    assert "DATEADD(DAY, -364, CAST(%s AS DATE))" in db.calls[2]
    assert "TotalMasIva" in db.calls[2]
    assert "TotalSinIva" not in db.calls[2]
    assert "brutas con IVA" in summary["metodologia_rotacion"]
    assert_decimal_safe(round_tripped(resp))


@pytest.mark.unit
def test_detail_empty_credit_sales_keeps_ar_available(monkeypatch):
    client, _db = ok_client(monkeypatch, [[HEADER], [], []])
    resp = cartera_detail_response("11460", client, now=NOW, include_summary=True)
    assert resp["status"] == "ok"
    assert resp["documents"] == []
    assert resp["summary"]["document_count"] == 0
    assert resp["summary"]["rotacion_credito"] is None
    assert resp["summary"]["dias_rotacion_credito"] is None
    assert resp["summary"]["dias_credito_promedio"] is None
    assert resp["summary"]["dias_mora_promedio"] is None
    assert resp["summary"]["rotacion_credito"] is None
    assert resp["summary"]["ventas_credito_365"] is None
    assert resp["summary"]["facturas_credito_365"] is None


@pytest.mark.unit
def test_storefront_detail_keeps_original_shape_without_credit_queries(monkeypatch):
    docs = [doc_row(Decimal("100000.00"))]
    client, db = ok_client(monkeypatch, [[HEADER], docs])
    resp = cartera_detail_response("11460", client, now=NOW)

    assert resp["status"] == "ok"
    assert "summary" not in resp
    assert "credit_notes" not in resp
    assert "saldo_neto" not in resp
    assert set(resp) == {
        "status",
        "reason",
        "currency",
        "as_of",
        "terceros_id",
        "company_name",
        "identificacion",
        "ciudad",
        "cupo_total",
        "open_total",
        "buckets",
        "document_count",
        "documents",
    }
    assert set(resp["buckets"]) == {
        "corriente",
        "vencido_30",
        "vencido_60",
        "vencido_90",
        "vencido_120",
        "vencido_360",
        "vencido_superior",
    }
    assert set(resp["documents"][0]) == {
        "documentos_codigo",
        "numero_factura",
        "fecha",
        "fecha_vence",
        "valor",
        "saldo",
    }
    assert len(db.calls) == 2
    assert all("v_banco_facturas" not in call for call in db.calls)


@pytest.mark.unit
def test_storefront_detail_keeps_missing_due_date_in_current_bucket(monkeypatch):
    doc = doc_row(Decimal("100000.00"))
    doc["fecha_vence"] = None
    client, _db = ok_client(monkeypatch, [[HEADER], [doc]])
    resp = cartera_detail_response("11460", client, now=NOW)

    assert "summary" not in resp
    assert "sin_vencimiento" not in resp["buckets"]
    assert resp["buckets"]["corriente"] == "100000.00"
    assert set(resp["documents"][0]) == {
        "documentos_codigo",
        "numero_factura",
        "fecha",
        "fecha_vence",
        "valor",
        "saldo",
    }


@pytest.mark.unit
def test_detail_enriched_sales_failure_keeps_invoices_and_logs(monkeypatch, caplog):
    docs = [doc_row(Decimal("100000.00"))]
    client, _db = ok_client(
        monkeypatch,
        [[HEADER], docs, RuntimeError("sales query failed"), []],
    )
    with caplog.at_level("WARNING", logger="modules.b2b.cartera"):
        resp = cartera_detail_response("11460", client, now=NOW, include_summary=True)

    assert resp["status"] == "ok"
    assert resp["document_count"] == 1
    assert resp["summary"]["rotacion_credito"] is None
    assert resp["summary"]["ventas_credito_365"] is None
    assert resp["summary"]["facturas_credito_365"] is None
    assert "credit-sales query failed" in caplog.text


@pytest.mark.unit
def test_detail_credit_notes_failure_hides_net_metrics_and_logs(monkeypatch, caplog):
    header = dict(HEADER, cupo=Decimal("800.00"))
    docs = [doc_row(Decimal("1000.00"))]
    sales = [
        {
            "credit_sales_365": Decimal("2000.00"),
            "total_sales_365": Decimal("3000.00"),
            "credit_invoice_count_365": 4,
            "invoice_count_365": 6,
        }
    ]
    client, _db = ok_client(
        monkeypatch,
        [[header], docs, sales, RuntimeError("credit notes query failed")],
    )
    with caplog.at_level("WARNING", logger="modules.b2b.cartera"):
        resp = cartera_detail_response("11460", client, now=NOW, include_summary=True)

    assert resp["status"] == "ok"
    assert resp["document_count"] == 1
    assert resp["documents"][0]["saldo"] == "1000.00"
    assert resp["open_total"] == "1000.00"
    assert resp["credit_notes"] == []
    assert resp["notas_credito_estado"] == "no_disponible"
    assert resp["saldo_neto"] is None
    summary = resp["summary"]
    assert summary["notas_credito_estado"] == "no_disponible"
    assert summary["notas_credito_count"] is None
    assert summary["notas_credito_total"] is None
    assert summary["saldo_neto"] is None
    assert summary["cupo_estado"] == "no_disponible"
    assert summary["cupo_disponible"] is None
    assert summary["exceso_cupo"] is None
    assert summary["utilizacion_cupo_pct"] is None
    assert summary["rotacion_credito"] is None
    assert summary["dias_rotacion_credito"] is None
    assert summary["ventas_credito_365"] == "2000.00"
    assert "credit-balance query failed" in caplog.text


@pytest.mark.unit
def test_detail_enriched_aux_queries_use_short_readonly_timeout(monkeypatch):
    class TimedDb:
        def __init__(self):
            self.timeouts: list[int] = []
            self.queries = 0

        def execute_query(self, sql, params=None):
            self.queries += 1
            if self.queries == 1:
                return [HEADER]
            return [doc_row(Decimal("100000.00"))]

        def execute_readonly_query(self, sql, params=None, *, timeout=None):
            self.timeouts.append(timeout)
            return []

    monkeypatch.setenv("B2B_ERP_MODE", "j3")
    monkeypatch.setenv("B2B_CREDIT_SALES_TIMEOUT", "3")
    db = TimedDb()
    resp = cartera_detail_response(
        "11460",
        J3CarteraClient(db_factory=lambda: db),
        now=NOW,
        include_summary=True,
    )

    assert resp["status"] == "ok"
    assert db.timeouts == [3, 3]


@pytest.mark.unit
def test_detail_zero_cupo_is_sin_cupo(monkeypatch):
    header = dict(HEADER, cupo=Decimal("0"))
    client, _db = ok_client(monkeypatch, [[header], [doc_row(Decimal("100.00"))]])
    resp = cartera_detail_response("11460", client, now=NOW, include_summary=True)

    summary = resp["summary"]
    assert summary["cupo_total"] == "0"
    assert summary["cupo_estado"] == "sin_cupo"
    assert summary["cupo_disponible"] is None
    assert summary["exceso_cupo"] is None
    assert summary["utilizacion_cupo_pct"] is None


@pytest.mark.unit
def test_detail_over_limit_and_partial_payment(monkeypatch):
    header = dict(HEADER, cupo=Decimal("400000.00"))
    doc = doc_row(Decimal("500000.00"))
    doc["valor"] = Decimal("600000.00")
    client, _db = ok_client(monkeypatch, [[header], [doc]])
    resp = cartera_detail_response("11460", client, now=NOW, include_summary=True)

    summary = resp["summary"]
    assert summary["total_facturado"] == "600000.00"
    assert summary["abonos"] == "100000.00"
    assert summary["open_total"] == "500000.00"
    assert summary["cupo_estado"] == "sobre_cupo"
    assert summary["exceso_cupo"] == "100000.00"
    assert summary["utilizacion_cupo_pct"] == "125.00"


@pytest.mark.unit
def test_detail_credit_notes_net_against_open_balance_and_cupo(monkeypatch):
    header = dict(HEADER, cupo=Decimal("100000.00"))
    docs = [doc_row(Decimal("43897.00"), codigo="FED", num="485546")]
    note = {
        "documentos_codigo": "DVE",
        "numero_factura": "16541",
        "fecha": date(2026, 11, 26),
        "fecha_vence": date(2026, 11, 26),
        "valor": Decimal("-6974685.00"),
        "saldo": Decimal("-6176972.00"),
    }
    client, _db = ok_client(monkeypatch, [[header], docs, [], [note]])
    resp = cartera_detail_response("32462", client, now=NOW, include_summary=True)

    summary = resp["summary"]
    assert resp["document_count"] == 1
    assert summary["open_total"] == "43897.00"
    assert summary["notas_credito_count"] == 1
    assert summary["notas_credito_total"] == "-6176972.00"
    assert summary["saldo_neto"] == "-6133075.00"
    assert summary["cupo_estado"] == "dentro_cupo"
    assert summary["cupo_disponible"] == "6233075.00"
    assert summary["rotacion_credito"] is None
    assert resp["credit_notes"][0]["documentos_codigo"] == "DVE"
    assert resp["credit_notes"][0]["saldo"] == "-6176972.00"


@pytest.mark.unit
def test_detail_missing_due_date_uses_unknown_aging(monkeypatch):
    doc = doc_row(Decimal("100000.00"))
    doc["fecha_vence"] = None
    client, _db = ok_client(monkeypatch, [[HEADER], [doc]])
    resp = cartera_detail_response("11460", client, now=NOW, include_summary=True)

    document = resp["documents"][0]
    summary = resp["summary"]
    assert document["fecha_vence"] == ""
    assert document["dias_vencido"] is None
    assert document["estado"] == "sin_vencimiento"
    assert document["bucket"] == "sin_vencimiento"
    assert resp["buckets"]["sin_vencimiento"] == "100000.00"
    assert summary["overdue_document_count"] == 0
    assert summary["current_document_count"] == 0
    assert summary["sin_vencimiento_count"] == 1
    assert summary["sin_vencimiento_total"] == "100000.00"
    assert summary["overdue_total"] == "0"
    assert summary["current_total"] == "0"
    assert summary["open_total"] == "100000.00"


@pytest.mark.unit
def test_detail_returns_long_invoice_list_without_cap(monkeypatch):
    docs = [doc_row(Decimal("100.00"), num=str(i)) for i in range(1, 151)]
    client, _db = ok_client(monkeypatch, [[HEADER], docs])
    resp = cartera_detail_response("11460", client, now=NOW, include_summary=True)

    assert resp["document_count"] == 150
    assert len(resp["documents"]) == 150


@pytest.mark.unit
def test_detail_default_date_uses_bogota_business_day(monkeypatch):
    import modules.b2b.cartera as cartera_module

    monkeypatch.setattr(cartera_module, "_business_today", lambda: date(2026, 12, 21))
    client, _db = ok_client(monkeypatch, [[HEADER], []])
    resp = cartera_detail_response("11460", client)

    assert resp["as_of"] == "2026-12-21"


@pytest.mark.unit
def test_detail_orders_documents_by_due_date(monkeypatch):
    docs = [
        doc_row(Decimal("50000.00"), num="3", vence=(2026, 9, 20)),
        doc_row(Decimal("100000.00")),
        doc_row(Decimal("250000.00"), num="2", vence=(2026, 10, 20)),
    ]
    client, _db = ok_client(monkeypatch, [[HEADER], docs])
    resp = cartera_detail_response("11460", client, now=NOW)
    nums = [d["numero_factura"] for d in resp["documents"]]
    assert nums == ["3", "1", "2"]


@pytest.mark.unit
def test_detail_invalid_terceros_id_never_touches_erp(monkeypatch):
    client, db = ok_client(monkeypatch, [[HEADER], []])
    for bad in ("", "abc", "0", "-5", None, True, "1146 0"):
        resp = cartera_detail_response(bad, client, now=NOW)
        assert resp["status"] == "unavailable"
        assert resp["reason"] == "terceros_id_invalid"
        assert resp["documents"] == []
    assert db.calls == []  # no ERP query ran
    live = cartera_detail_response("11460", client, now=NOW)
    assert live["status"] == "ok"


@pytest.mark.unit
def test_detail_unknown_customer_fails_closed(monkeypatch):
    client, _db = ok_client(monkeypatch, [[]])
    resp = cartera_detail_response("999", client, now=NOW)
    assert resp["status"] == "unavailable"
    assert resp["reason"] == "customer_not_found"


@pytest.mark.unit
def test_detail_erp_disabled(monkeypatch):
    monkeypatch.delenv("B2B_ERP_MODE", raising=False)
    client = J3CarteraClient(db_factory=lambda: FakeDb([[]]))
    resp = cartera_detail_response("11460", client, now=NOW)
    assert resp["status"] == "unavailable"
    assert resp["reason"] == "b2b_erp_disabled"


@pytest.mark.unit
def test_detail_db_failure_and_timeout_map_fail_closed(monkeypatch):
    monkeypatch.setenv("B2B_ERP_MODE", "j3")

    class Boom:
        def execute_query(self, sql, params=None):
            raise ConnectionError("dead wire")

    class Slow:
        def execute_query(self, sql, params=None):
            raise RuntimeError("connection timeout after 10060 ms")

    resp = cartera_detail_response(
        "1", J3CarteraClient(db_factory=lambda: Boom()), now=NOW
    )
    assert resp == json.loads(json.dumps(resp))
    assert resp["status"] == "unavailable"
    assert resp["reason"] == "j3_unavailable"
    resp2 = cartera_detail_response(
        "1", J3CarteraClient(db_factory=lambda: Slow()), now=NOW
    )
    assert resp2["reason"] == "erp_timeout"


@pytest.mark.unit
def test_detail_no_contact_or_cost_keys_leak(monkeypatch):
    header = dict(HEADER)
    header["phone_bait"] = "3105550000"
    header["cellular"] = "3105550000"
    header["costo"] = Decimal("1.00")
    client, _db = ok_client(monkeypatch, [[header], [doc_row(Decimal("100.00"))]])
    resp = cartera_detail_response("11460", client, now=NOW)
    flat = json.dumps(round_tripped(resp))
    for needle in ("phone_bait", "cellular", "costo", "3105550000"):
        assert needle not in flat
    assert "900123456" in flat  # the member's own NIT is display data


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------


def summary_row(**over):
    row = {
        "terceros_id": 11460,
        "identificacion": "900123456",
        "nombres": "EMPRESA PRUEBA SAS",
        "ciudad": "NEIVA",
        "cupo": Decimal("5000000.0000"),
        "documents": 2,
        "open_total": Decimal("350000.00"),
        "corriente": Decimal("0.00"),
        "vencido_30": Decimal("250000.00"),
        "vencido_60": Decimal("100000.00"),
        "vencido_90": Decimal("0.00"),
        "vencido_120": Decimal("0.00"),
        "vencido_360": Decimal("0.00"),
        "vencido_superior": Decimal("0.00"),
        "sin_vencimiento": Decimal("0.00"),
        "sin_vencimiento_count": 0,
    }
    row.update(over)
    return row


@pytest.mark.unit
def test_summary_ok_whitelisted_shapes(monkeypatch):
    db_rows = [
        summary_row(),
        summary_row(terceros_id=27633, open_total=Decimal("99.00")),
    ]
    client, _db = ok_client(monkeypatch, [db_rows])
    resp = cartera_summary_response(None, client)
    assert resp["status"] == "ok"
    assert resp["client_count"] == 2
    assert resp["clients"][0]["open_total"] == "350000.00"
    assert resp["clients"][0]["terceros_id"] == "11460"
    assert resp["clients"][0]["buckets"]["vencido_30"] == "250000.00"
    assert resp["clients"][0]["overdue_total"] == "350000.00"
    safe = round_tripped(resp)
    assert_decimal_safe(safe)


@pytest.mark.unit
def test_summary_unknown_due_bucket_is_accounted(monkeypatch):
    row = summary_row(
        open_total=Decimal("450000.00"),
        sin_vencimiento=Decimal("100000.00"),
        sin_vencimiento_count=1,
    )
    client, _db = ok_client(monkeypatch, [[row]])
    resp = cartera_summary_response(None, client)
    account = resp["clients"][0]
    assert account["buckets"]["sin_vencimiento"] == "100000.00"
    assert account["sin_vencimiento_count"] == 1
    assert account["sin_vencimiento_total"] == "100000.00"
    assert sum(Decimal(v) for v in account["buckets"].values()) == Decimal(
        account["open_total"]
    )


@pytest.mark.unit
def test_summary_unknown_due_only_is_not_overdue(monkeypatch):
    row = summary_row(
        documents=1,
        open_total=Decimal("100000.00"),
        corriente=Decimal("0.00"),
        vencido_30=Decimal("0.00"),
        vencido_60=Decimal("0.00"),
        vencido_90=Decimal("0.00"),
        vencido_120=Decimal("0.00"),
        vencido_360=Decimal("0.00"),
        vencido_superior=Decimal("0.00"),
        sin_vencimiento=Decimal("100000.00"),
        sin_vencimiento_count=1,
    )
    client, _db = ok_client(monkeypatch, [[row]])
    resp = cartera_summary_response(None, client)
    account = resp["clients"][0]
    assert account["overdue_total"] == "0.00"
    assert account["buckets"]["sin_vencimiento"] == "100000.00"
    assert account["sin_vencimiento_total"] == "100000.00"


@pytest.mark.unit
def test_summary_sql_separates_missing_due_dates():
    from modules.b2b.j3_cartera import build_cartera_summary_sql

    sql = " ".join(build_cartera_summary_sql(200).split())
    assert "GETDATE()" not in sql
    assert "CAST(%s AS DATE) AS as_of" in sql
    assert sql.count("%s") == 1
    assert "v.FechaVence IS NULL" in sql
    assert "AS sin_vencimiento," in sql
    assert "AS sin_vencimiento_count" in sql


@pytest.mark.unit
def test_summary_sql_buckets_boundaries_and_totals(monkeypatch):
    import re
    import sqlite3

    import business_analyzer.core.j3system_sales_warehouse as warehouse
    from modules.b2b.j3_cartera import build_cartera_summary_sql

    monkeypatch.setattr(warehouse, "qualified_j3_table", lambda name: name)
    sql = build_cartera_summary_sql(200)
    sqlite_sql = re.sub(r"^SELECT TOP \d+", "SELECT", sql, count=1, flags=re.M)
    sqlite_sql = sqlite_sql.replace("CAST(%s AS DATE)", "date(%s)")
    sqlite_sql = re.sub(
        r"DATEDIFF\(DAY,\s*v\.FechaVence,\s*d\.as_of\)",
        "CAST(julianday(d.as_of) - julianday(v.FechaVence) AS INTEGER)",
        sqlite_sql,
    )
    sqlite_sql = sqlite_sql.replace("%s", "?")
    sqlite_sql = f"{sqlite_sql} LIMIT 200"

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE VCarCarteraCliente (
            TercerosID INTEGER,
            TercerosIdentificacion TEXT,
            TercerosNombres TEXT,
            TercerosCupoCredito NUMERIC,
            FechaVence DATE,
            SaldoCartera NUMERIC
        )
        """
    )
    as_of = date(2026, 1, 31)
    cases = [
        ("corriente", -5, 1100),
        ("corriente", 0, 1200),
        ("vencido_30", 1, 1300),
        ("vencido_30", 30, 1400),
        ("vencido_60", 31, 1500),
        ("vencido_60", 60, 1600),
        ("vencido_90", 61, 1700),
        ("vencido_90", 90, 1800),
        ("vencido_120", 91, 1900),
        ("vencido_120", 120, 2000),
        ("vencido_360", 121, 2100),
        ("vencido_360", 360, 2200),
        ("vencido_superior", 361, 2300),
    ]
    expected = {
        "corriente": 0,
        "vencido_30": 0,
        "vencido_60": 0,
        "vencido_90": 0,
        "vencido_120": 0,
        "vencido_360": 0,
        "vencido_superior": 0,
        "sin_vencimiento": 0,
    }
    rows = []
    for bucket, days, amount in cases:
        expected[bucket] += amount
        due = (as_of - timedelta(days=days)).isoformat()
        rows.append((11460, "900123456", "EMPRESA PRUEBA SAS", 5000000, due, amount))
    expected["sin_vencimiento"] = 2400
    rows.append((11460, "900123456", "EMPRESA PRUEBA SAS", 5000000, None, 2400))
    rows.append(
        (11460, "900123456", "EMPRESA PRUEBA SAS", 5000000, as_of.isoformat(), 0)
    )
    rows.append(
        (11460, "900123456", "EMPRESA PRUEBA SAS", 5000000, as_of.isoformat(), -999)
    )
    conn.executemany("INSERT INTO VCarCarteraCliente VALUES (?, ?, ?, ?, ?, ?)", rows)
    result = conn.execute(sqlite_sql, (as_of.isoformat(),)).fetchone()
    assert result is not None
    for key, value in expected.items():
        assert int(result[key]) == value, key
    assert int(result["sin_vencimiento_count"]) == 1
    assert int(result["documents"]) == len(cases) + 1
    assert int(result["open_total"]) == sum(expected.values())


@pytest.mark.unit
def test_summary_exterior_keys_and_bait_rows_never_pass(monkeypatch):
    row = summary_row()
    row["telefono"] = "3105550000"
    row["celular"] = "3105550000"
    bucket_rows = [["telefono"]], [row]
    del bucket_rows
    client, _db = ok_client(monkeypatch, [[row]])
    resp = cartera_summary_response(None, client)
    flat = json.dumps(round_tripped(resp))
    for needle in ("telefono", "celular", "3105550000"):
        assert needle not in flat


@pytest.mark.unit
def test_summary_cap_bounds(monkeypatch):
    client, db = ok_client(monkeypatch, [[]])
    for bad in (0, -1, SUMMARY_MAX_ROWS_CAP + 1, "1001", "1.5", [200]):
        resp = cartera_summary_response(bad, client)
        assert resp["status"] == "unavailable"
        assert resp["reason"] == "invalid_max_rows"
    assert db.calls == []
    assert cartera_summary_response(None, client)["status"] == "ok"
    assert cartera_summary_response("50", client)["status"] == "ok"
    top_queries = [c for c in db.calls if "TOP " in c]
    assert f"TOP {200}" in top_queries[-2]  # default run = 200 rows
    assert "TOP 50" in top_queries[-1]  # explicit "50"


@pytest.mark.unit
def test_summary_uses_bound_bogota_business_date(monkeypatch):
    import modules.b2b.cartera as cartera_module

    monkeypatch.setattr(cartera_module, "_business_today", lambda: date(2026, 12, 21))
    client, db = ok_client(monkeypatch, [[summary_row()], [summary_row()]])
    resp = cartera_summary_response(None, client)
    assert resp["status"] == "ok"
    assert resp["as_of"] == "2026-12-21"
    assert db.params[-1] == ("2026-12-21",)

    explicit = cartera_summary_response(None, client, now=date(2026, 1, 31))
    assert explicit["status"] == "ok"
    assert explicit["as_of"] == "2026-01-31"
    assert db.params[-1] == ("2026-01-31",)


@pytest.mark.unit
def test_summary_non_list_result_fails_closed(monkeypatch):
    client, _db = ok_client(monkeypatch, [{"unexpected": "shape"}])
    resp = cartera_summary_response(None, client)
    assert resp["status"] == "unavailable"
    assert resp["reason"] == "j3_unavailable"


@pytest.mark.unit
def test_summary_db_failure_fails_closed(monkeypatch):
    monkeypatch.setenv("B2B_ERP_MODE", "j3")

    class Boom:
        def execute_query(self, sql, params=None):
            raise ConnectionError("dead wire")

    resp = cartera_summary_response(None, J3CarteraClient(db_factory=lambda: Boom()))
    assert resp == json.loads(json.dumps(resp))
    assert resp["status"] == "unavailable"
    assert resp["reason"] == "j3_unavailable"


# ---------------------------------------------------------------------------
# registration + audience isolation (R22)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_cartera_tools_are_b2b_scoped():
    try:
        reg = get_default_registry()
        for name in ("b2b.cartera_detail", "b2b.cartera_summary"):
            spec = reg.get(name)
            assert spec.scope is ToolScope.B2B_CARTERA
            assert spec.public_safe is False
    finally:
        reset_default_registry()


@pytest.mark.unit
def test_public_agent_sales_cannot_use_cartera():
    try:
        reg = get_default_registry()
        for audience in (Audience.PUBLIC, Audience.AGENT, Audience.SALES):
            with pytest.raises(ToolPermissionError):
                reg.call(
                    "b2b.cartera_detail",
                    {"terceros_id": "1"},
                    context=ToolContext(audience=audience),
                )
            with pytest.raises(ToolPermissionError):
                reg.call(
                    "b2b.cartera_summary",
                    {"max_rows": 10},
                    context=ToolContext(audience=audience),
                )
    finally:
        reset_default_registry()


@pytest.mark.unit
def test_audience_b2b_includes_cartera_and_public_does_not():
    b2b = scopes_for_audience(Audience.B2B)
    assert {
        ToolScope.B2B_QUOTE,
        ToolScope.B2B_CREDIT,
        ToolScope.B2B_ORDER,
        ToolScope.B2B_STOCK,
        ToolScope.B2B_CARTERA,
    } <= b2b
    public = scopes_for_audience(Audience.PUBLIC)
    assert ToolScope.B2B_CARTERA not in public
