"""R31: strict consumed-word parser, plan labels, names, VAT and J3 refusals."""

from __future__ import annotations

import re
import sqlite3
from datetime import date

import pytest

from business_analyzer.ai import bi_api
from business_analyzer.ai.answer_quality import present_answer
from business_analyzer.ai.deterministic_sql import (
    build_query_plan,
    deterministic_refusal,
    deterministic_sql,
    route_deterministic,
)

TODAY = date(2026, 12, 17)


@pytest.fixture(autouse=True)
def _freeze(monkeypatch):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: TODAY,
    )


SCHEMA = """
CREATE TABLE banco_datos (
    Fecha TEXT,
    DocumentosCodigo TEXT,
    NumeroDocumento TEXT,
    TotalSinIva REAL,
    TotalMasIva REAL,
    ValorCosto REAL,
    Cantidad REAL,
    marca TEXT,
    proveedor TEXT,
    ArticulosCodigo TEXT,
    ArticulosNombre TEXT,
    AlmacenCodigo TEXT,
    vendedor_codigo TEXT,
    VendedorFactura TEXT,
    TercerosID TEXT,
    TercerosNombres TEXT,
    categoria TEXT,
    subcategoria TEXT,
    DiasCredito INTEGER
)
"""

ROWS = [
    (
        "2026-11-03",
        "FED",
        "1",
        100,
        119,
        60,
        2,
        "SIKA",
        "P1",
        "A1",
        "PRODUCTO UNO",
        "GEN",
        "V1",
        "CARLOS EFREY PASCUAS",
        "C1",
        "FERRETERIA UNO",
        "CatA",
        "Sub1",
        0,
    ),
    (
        "2026-11-04",
        "FET",
        "2",
        50,
        59.5,
        20,
        1,
        "CEMEX",
        "P2",
        "A2",
        "PRODUCTO DOS",
        "GEN",
        "V2",
        "YULI ALEJANDRA",
        "C2",
        "FERRETERIA DOS",
        "CatB",
        "Sub2",
        30,
    ),
    (
        "2026-11-05",
        "FEF",
        "3",
        25,
        29.75,
        10,
        1,
        "SIKA",
        "P1",
        "A1",
        "PRODUCTO UNO",
        "GEN",
        "V1",
        "CARLOS EFREY PASCUAS",
        "C1",
        "FERRETERIA UNO",
        "CatA",
        "Sub1",
        0,
    ),
]


def _sqlite_sql(sql: str) -> str:
    text = re.sub(r"(?i)\bSELECT\s+TOP\s+\(?\s*\d+\s*\)?", "SELECT ", sql, count=1)
    text = re.sub(r"(?i)\b(decimal|numeric)\s*\(\s*\d+\s*,\s*\d+\s*\)", "REAL", text)
    text = re.sub(
        r"(?i)CONCAT\(([^,]+),\s*'([^']*)',\s*([^)]+)\)",
        r"(\1 || '\2' || \3)",
        text,
    )
    text = text.replace(
        "CONVERT(varchar(40), vendedor_codigo)",
        "CAST(vendedor_codigo AS TEXT)",
    )
    text = text.replace("CONVERT(varchar(10), Fecha, 120)", "Fecha")
    text = text.replace("MONTH(Fecha)", "CAST(strftime('%m', Fecha) AS INTEGER)")
    return text


def _query(question: str):
    sql = deterministic_sql(question)
    assert sql is not None, question
    conn = sqlite3.connect(":memory:")
    conn.execute(SCHEMA)
    conn.executemany(
        "INSERT INTO banco_datos VALUES (" + ",".join("?" * 19) + ")",
        ROWS,
    )
    conn.commit()
    try:
        cursor = conn.execute(_sqlite_sql(sql))
        names = [item[0] for item in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]
    finally:
        conn.close()


@pytest.mark.parametrize(
    "question",
    [
        "Ventas por bodega en noviembre de 2025",
        "Ventas por semana en noviembre de 2025",
        "Ventas por subcategoría en noviembre de 2025",
        "Ventas de este mes con el mes pasado",
        "Ventas de este año en marzo por marca",
        "Ventas por marca en la sede norte en noviembre de 2025",
        "Ventas por marca por vendedor en noviembre de 2025",
        "Porcentaje de ventas por marca en noviembre de 2025",
        "Ventas por vendedor y marca en noviembre de 2025",
        "Ventas por vendedor en noviembre de 2025 y octubre",
        "Cantidad de productos vendidos por marca en noviembre de 2025",
    ],
)
def test_review_questions_are_correct_or_refused(question):
    route = route_deterministic(question)
    if "Cantidad de productos" in question:
        assert route.kind == "sql" and "SUM(Cantidad)" in route.sql
    else:
        assert route.kind == "refusal"


def test_credit_and_document_type_respect_vat_basis():
    credit_sin = deterministic_sql(
        "Ventas sin IVA a crédito vs contado en noviembre de 2026"
    )
    credit_con = deterministic_sql(
        "Ventas con IVA a crédito vs contado en noviembre de 2026"
    )
    assert credit_sin and "SUM(TotalSinIva)" in credit_sin
    assert credit_sin and "SUM(TotalMasIva)" not in credit_sin
    assert credit_con and "SUM(TotalMasIva)" in credit_con

    doc_sin = deterministic_sql(
        "Ventas por tipo de documento sin IVA en noviembre de 2025"
    )
    doc_con = deterministic_sql(
        "Ventas por tipo de documento con IVA en noviembre de 2025"
    )
    assert doc_sin and "SUM(TotalSinIva) AS ImporteFactura" in doc_sin
    assert doc_sin and "SUM(TotalMasIva) AS ImporteFactura" not in doc_sin
    assert doc_con and "SUM(TotalMasIva) AS ImporteFactura" in doc_con


def test_period_and_branch_comparisons_use_vat_default():
    period = deterministic_sql(
        "Compara ventas de noviembre de 2025 contra noviembre de 2024"
    )
    branch = deterministic_sql(
        "Compara ventas de noviembre de 2025 entre Almacén Principal y Calle 5"
    )
    assert period and "TotalMasIva" in period and "valor_a" in period
    assert branch and "TotalMasIva" in branch and "valor_b" in branch


def test_labels_are_built_from_the_plan_with_real_dates_and_default_limit():
    annual = present_answer(
        "Ventas sin IVA de este año",
        {"type": "df", "ok": True, "columns": ["valor"], "rows": [{"valor": 1}]},
    )["presentation"]
    assert annual["period"]["start"] == "2026-01-01"
    assert annual["period"]["end_exclusive"] == "2026-12-18"
    assert annual["period"]["partial"] is True
    assert any("hasta 2026-12-17" in note for note in annual["limitations"])

    default_vat = present_answer(
        "Ventas por vendedor en noviembre de 2026",
        {"type": "df", "ok": True, "columns": ["valor"], "rows": [{"valor": 1}]},
    )["presentation"]
    assert default_vat["vat_basis"] == "con_iva"
    assert any("TotalMasIva" in note for note in default_vat["limitations"])

    ranking = present_answer(
        "Vendedores con mejor desempeño este mes",
        {"type": "df", "ok": True, "columns": ["valor"], "rows": [{"valor": 1}]},
    )["presentation"]
    assert ranking["row_limit"] == 10
    assert any("primeros 10" in note for note in ranking["limitations"])
    assert "TOP 10" in deterministic_sql("Vendedores con mejor desempeño este mes")


def test_group_and_rank_show_names_beside_codes():
    vendor_rows = _query("Ventas sin IVA por vendedor en noviembre de 2026")
    by_code = {row["clave"]: row["nombre"] for row in vendor_rows}
    assert by_code == {
        "V1": "CARLOS EFREY PASCUAS",
        "V2": "YULI ALEJANDRA",
    }
    product_rows = _query("Ventas sin IVA por producto en noviembre de 2026")
    assert {row["clave"]: row["nombre"] for row in product_rows} == {
        "A1": "PRODUCTO UNO",
        "A2": "PRODUCTO DOS",
    }
    customer_rows = _query("Ventas sin IVA por cliente en noviembre de 2026")
    assert {row["clave"]: row["nombre"] for row in customer_rows} == {
        "C1": "FERRETERIA UNO",
        "C2": "FERRETERIA DOS",
    }
    ranked = _query(
        "¿Cuáles son los tres productos con menor utilidad bruta en noviembre de 2026?"
    )
    assert ranked  # ranking SQL includes the name column


@pytest.mark.parametrize(
    "question",
    [
        "OTIF de entregas por bodega en J3System",
        "OTIF de entregas por bodega en J3System en noviembre de 2024",
        "PyG contable por clase PUC (ingresos, gastos, costos) en J3System en noviembre de 2024",
        "Tasa de aceptación de factura electrónica DIAN por tipo de documento en noviembre de 2024",
        "Tasa de conversión de cotizaciones a factura por vendedor en J3System en noviembre de 2024",
        "SKUs con inventario crítico y alta rotación en J3System en noviembre de 2024",
        "Conciliación de devoluciones ERP vs banco_datos por categoría en noviembre de 2024",
    ],
)
def test_fixed_date_j3_reports_are_refused(question):
    route = route_deterministic(question)
    assert route.kind == "refusal"
    assert route.sql is None
    assert "2024-12-01" not in str(route.sql)


@pytest.mark.parametrize(
    "question",
    [
        "OTIF de entregas por bodega en J3System",
        "OTIF de entregas por bodega en J3System en noviembre de 2024",
        "OTIF de entregas por bodega",
        "Informe OTIF de diciembre de 2024",
        "Reporte OTIF de J3System en diciembre de 2024",
    ],
)
def test_otif_refusal_explains_it_is_unsupported(question):
    route = route_deterministic(question)
    assert route.kind == "refusal"
    assert route.failure_kind == "unsupported"
    assert route.message is not None
    assert "OTIF" in route.message
    assert "no está soportado" in route.message
    assert "indique una consulta de ventas por almacén con periodo" not in (
        route.message.lower()
    )


@pytest.mark.parametrize(
    "question",
    [
        "Informe OTIF de diciembre de 2024",
        "Reporte OTIF de diciembre de 2024",
        "Informe OTIF de J3System en noviembre de 2024",
    ],
)
def test_report_prefixed_otif_is_refused_before_manager_routing(question):
    from business_analyzer.ai.capability import preflight_question

    refusal = deterministic_refusal(question)
    assert refusal is not None
    kind, message = refusal
    assert kind == "unsupported"
    assert "OTIF" in message
    assert "no está soportado" in message

    preflight = preflight_question(question)
    assert preflight is not None
    assert preflight["failure_kind"] == "unsupported"
    assert "OTIF" in preflight["error"]
    assert "Indique un periodo cerrado" not in preflight["error"]


@pytest.mark.parametrize(
    "question",
    [
        "Informe gerencial de ventas de mayo de 2024",
        "Informe gerencial con PyG de mayo de 2024 en PDF",
        "Genera el informe gerencial de mayo de 2024 con PyG",
    ],
)
def test_manager_report_requests_still_route_after_otif_fix(question):
    from business_analyzer.ai.capability import preflight_question

    assert deterministic_refusal(question) is None
    assert preflight_question(question) is None


@pytest.mark.parametrize(
    "question",
    [
        "Informe OTIF de diciembre de 2024",
        "Ventas por color en diciembre de 2024",
    ],
)
def test_unsupported_presentation_does_not_claim_a_missing_period(question):
    presentation = present_answer(
        question,
        {
            "ok": False,
            "type": "error",
            "failure_kind": "unsupported",
            "error": "La consulta o el informe solicitado no está soportado.",
        },
    )["presentation"]
    assert not any("no fija un periodo" in note for note in presentation["limitations"])
    assert any("No se inventó" in note for note in presentation["limitations"])


def test_otif_refusal_presentation_with_period_omits_missing_period_note():
    question = "OTIF de entregas por bodega en J3System en noviembre de 2024"
    route = route_deterministic(question)
    assert route.kind == "refusal"
    assert route.failure_kind == "unsupported"
    presentation = present_answer(
        question,
        {
            "ok": False,
            "type": "error",
            "failure_kind": route.failure_kind,
            "error": route.message,
        },
    )["presentation"]
    assert "OTIF" in presentation["answer"]
    assert not any("no fija un periodo" in note for note in presentation["limitations"])


def test_presentation_keeps_missing_period_note_when_period_is_absent():
    presentation = present_answer(
        "Ventas por marca",
        {
            "ok": False,
            "type": "error",
            "failure_kind": "unsupported",
            "error": "Esa pregunta no está soportada.",
        },
    )["presentation"]
    assert any("no fija un periodo" in note for note in presentation["limitations"])


def test_j3_warehouse_requires_period_and_uses_it_when_given():
    without = route_deterministic("Ventas del almacén FLO en J3System")
    assert without.kind == "refusal"
    with_period = route_deterministic(
        "Ventas del almacén FLO en J3System en noviembre de 2024"
    )
    assert with_period.kind == "sql"
    assert "v.Fecha BETWEEN '2024-11-01' AND '2024-11-30'" in with_period.sql
    assert "a.AlmacenCodigo = 'FLO'" in with_period.sql
    grouped = route_deterministic(
        "Ventas agrupadas por bodega en J3System en noviembre de 2024"
    )
    assert grouped.kind == "sql"
    assert "v.Fecha BETWEEN '2024-11-01' AND '2024-11-30'" in grouped.sql


def test_vendor_name_must_identify_one_vendor():
    question = "Ventas por vendedor CARLOS EFREY PASCUAS en noviembre de 2026"
    plan = build_query_plan(question)
    assert plan is not None
    assert [item.kind for item in plan.filters] == ["vendor_name"]
    assert (
        "UPPER(LTRIM(RTRIM(COALESCE(VendedorFactura, '')))) = 'CARLOS EFREY PASCUAS'"
        in deterministic_sql(question)
    )
    assert (
        route_deterministic("Ventas por vendedor en noviembre de 2026 y octubre").kind
        == "refusal"
    )

    class ExplodingEngine:
        def __init__(self, rows):
            self.calls = 0
            self.db = self
            self.rows = rows

        def execute_readonly_query(self, sql, timeout=None):
            assert "COUNT(DISTINCT" in sql
            return self.rows

        def generate_sql(self, **kwargs):
            self.calls += 1
            raise AssertionError("ambiguous vendor name must refuse before SQL")

    for rows in ([{"n": 0}], [{"n": 2}]):
        engine = ExplodingEngine(rows)
        result = bi_api.ask_nl(question, vn=engine)
        assert result["ok"] is False
        assert result["failure_kind"] == "ambiguous"
        assert engine.calls == 0
