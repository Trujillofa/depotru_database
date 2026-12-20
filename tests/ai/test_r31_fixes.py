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


def test_appended_semantic_words_are_never_silently_ignored():
    bases = [
        "Ventas sin IVA en noviembre de 2025",
        "Ventas sin IVA por vendedor en noviembre de 2025",
        "Top 5 marcas por ventas sin IVA en noviembre de 2025",
        "Compara ventas sin IVA de noviembre de 2025 contra noviembre de 2024",
        "Ventas sin IVA de la sucursal FEF en noviembre de 2025",
        "Ventas sin IVA a crédito vs contado en noviembre de 2025",
        "Ventas sin IVA de cada día de la semana en noviembre de 2025",
    ]
    words = [
        "bodega",
        "semana",
        "subcategoria",
        "norte",
        "porcentaje",
        "octubre",
        "marzo",
        "marca",
        "vendedor",
        "cliente",
        "producto",
        "proveedor",
        "categoria",
        "sucursal",
        "sede",
        "unidades",
        "cantidad",
        "costo",
        "utilidad",
        "margen",
        "iva",
        "ticket",
        "ganancia",
        "rentabilidad",
        "facturacion",
        "devolucion",
        "credito",
        "contado",
        "comparacion",
        "contra",
        "versus",
        "mayor",
        "menor",
        "top",
        "promedio",
        "maximo",
        "minimo",
        "total",
        "por",
        "cada",
    ]
    for base in bases:
        base_sql = deterministic_sql(base)
        assert base_sql, base
        for word in words:
            route = route_deterministic(base + " " + word)
            assert route.kind == "refusal" or route.sql != base_sql, (base, word)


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
