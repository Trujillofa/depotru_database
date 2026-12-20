"""R31.1: grouped period and branch comparisons preserve every plan dimension."""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from unittest.mock import MagicMock

import pytest

from business_analyzer.ai import bi_api
from business_analyzer.ai.base import AIVanna
from business_analyzer.ai.deterministic_sql import (
    build_query_plan,
    deterministic_sql,
    render_plan,
    route_deterministic,
)

TODAY = date(2026, 12, 17)

SCHEMA = """
CREATE TABLE banco_datos (
    Fecha TEXT, DocumentosCodigo TEXT, NumeroDocumento TEXT,
    TotalSinIva REAL, TotalMasIva REAL, ValorCosto REAL, Cantidad REAL,
    marca TEXT, proveedor TEXT, ArticulosCodigo TEXT, ArticulosNombre TEXT,
    AlmacenCodigo TEXT, vendedor_codigo TEXT, VendedorFactura TEXT,
    TercerosID TEXT, TercerosNombres TEXT, categoria TEXT,
    subcategoria TEXT, DiasCredito INTEGER
)
"""

ROWS = [
    (
        "2025-11-03",
        "FED",
        "1",
        100,
        119,
        60,
        2,
        "SIKA",
        "P1",
        "A1",
        "PROD UNO",
        "G",
        "V1",
        "CARLOS",
        "C1",
        "CLIENTE UNO",
        "CatA",
        "Sub1",
        0,
    ),
    (
        "2025-11-04",
        "FET",
        "2",
        50,
        59.5,
        20,
        1,
        "CEMEX",
        "P2",
        "A2",
        "PROD DOS",
        "G",
        "V2",
        "YULI",
        "C2",
        "CLIENTE DOS",
        "CatB",
        "Sub2",
        30,
    ),
    (
        "2024-11-03",
        "FED",
        "3",
        80,
        95.2,
        40,
        2,
        "SIKA",
        "P1",
        "A1",
        "PROD UNO",
        "G",
        "V1",
        "CARLOS",
        "C1",
        "CLIENTE UNO",
        "CatA",
        "Sub1",
        0,
    ),
    (
        "2024-11-04",
        "FET",
        "4",
        70,
        83.3,
        30,
        1,
        "CORONA",
        "P3",
        "A3",
        "PROD TRES",
        "G",
        "V2",
        "YULI",
        "C3",
        "CLIENTE TRES",
        "CatB",
        "Sub2",
        30,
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
        "INSERT INTO banco_datos VALUES (" + ",".join("?" * 19) + ")", ROWS
    )
    try:
        cursor = conn.execute(_sqlite_sql(sql))
        names = [item[0] for item in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _freeze(monkeypatch):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: TODAY,
    )


PERIOD_DIMS = (
    ("marca", "marca"),
    ("vendedor", "vendedor_codigo"),
    ("categoría", "categoria"),
    ("cliente", "TercerosID"),
    ("producto", "ArticulosCodigo"),
    ("proveedor", "proveedor"),
)


@pytest.mark.parametrize("spanish,column", PERIOD_DIMS)
def test_period_comparison_preserves_grouping(spanish, column):
    question = (
        f"Compara ventas sin IVA por {spanish} de noviembre de 2025 "
        "contra noviembre de 2024."
    )
    plan = build_query_plan(question)
    assert plan is not None and plan.grouping is not None
    assert plan.comparison == "period"
    sql = render_plan(plan)
    assert sql is not None
    assert "GROUP BY" in sql.upper()
    expected_group = {
        "proveedor": "UPPER(LTRIM(RTRIM(proveedor)))",
    }.get(column, column)
    assert f"GROUP BY {expected_group}" in sql or (
        column == "vendedor_codigo" and "GROUP BY COALESCE(CONVERT(varchar(40)" in sql
    )
    assert "valor_a" in sql and "valor_b" in sql
    rows = _query(question)
    assert rows
    assert {"clave", "valor_a", "valor_b"} <= set(rows[0])


@pytest.mark.parametrize("spanish,column", PERIOD_DIMS)
def test_branch_comparison_preserves_grouping(spanish, column):
    question = (
        f"Compara ventas sin IVA por {spanish} entre FED y FET en noviembre de 2025."
    )
    plan = build_query_plan(question)
    assert plan is not None and plan.grouping is not None
    assert plan.comparison == "branches"
    sql = render_plan(plan)
    assert sql is not None
    assert "GROUP BY" in sql.upper()
    expected_group = {
        "proveedor": "UPPER(LTRIM(RTRIM(proveedor)))",
    }.get(column, column)
    assert f"GROUP BY {expected_group}" in sql or (
        column == "vendedor_codigo" and "GROUP BY COALESCE(CONVERT(varchar(40)" in sql
    )
    rows = _query(question)
    assert rows
    assert {"clave", "valor_a", "valor_b"} <= set(rows[0])


def test_grouped_comparisons_include_names_for_identity_dimensions():
    for dim, label in (
        ("vendedor", "VendedorFactura"),
        ("cliente", "TercerosNombres"),
        ("producto", "ArticulosNombre"),
    ):
        sql = deterministic_sql(
            f"Compara ventas sin IVA por {dim} entre FED y FET en noviembre de 2025."
        )
        assert sql is not None
        assert f"MAX({label}) AS nombre" in sql


def test_branch_comparison_preserves_requested_branch_order_and_metric():
    sql = deterministic_sql(
        "Compara la utilidad bruta por marca entre FET y FED en noviembre de 2025."
    )
    assert sql is not None
    assert "GROUP BY marca" in sql
    assert sql.index("DocumentosCodigo = 'FET'") < sql.index("DocumentosCodigo = 'FED'")
    assert "TotalSinIva - ValorCosto" in sql


def test_grouped_document_and_customer_counts():
    docs = deterministic_sql(
        "Compara el número de documentos por marca entre FED y FET "
        "en noviembre de 2025."
    )
    assert (
        docs is not None and "COUNT(DISTINCT CASE" in docs and "GROUP BY marca" in docs
    )
    customers = deterministic_sql(
        "Compara clientes distintos por categoría de noviembre de 2025 "
        "contra noviembre de 2024."
    )
    assert customers is not None
    assert "COUNT(DISTINCT CASE" in customers and "GROUP BY categoria" in customers


def test_branch_comparison_can_group_by_day_same_period():
    sql = deterministic_sql(
        "Compara ventas sin IVA por día entre FED y FET en noviembre de 2025."
    )
    assert sql is not None
    assert "CONVERT(varchar(10), Fecha, 120)" in sql
    assert "GROUP BY CONVERT(varchar(10), Fecha, 120)" in sql


def test_period_comparison_grouped_by_day_requires_alignment_not_silent_total():
    question = "Compara ventas por día de noviembre de 2025 contra noviembre de 2024."
    route = route_deterministic(question)
    assert route.kind == "refusal"
    assert route.sql is None
    assert route.failure_kind in {"ambiguous", "unsupported"}


def test_grouped_branch_comparison_reaches_execution_with_grouping():
    vn = object.__new__(AIVanna)
    vn._init_manager_report_context()
    vn.provider = "groq"
    vn._query_cache = MagicMock()
    vn.db = MagicMock()
    vn.db.execute_readonly_query.return_value = [
        {"clave": "SIKA", "valor_a": 100, "valor_b": 80}
    ]
    result = bi_api.ask_nl(
        "Compara ventas sin IVA por marca entre FED y FET en noviembre de 2025.",
        vn=vn,
    )
    assert result["ok"] is True
    executed = vn.db.execute_readonly_query.call_args[0][0]
    assert "GROUP BY marca" in executed


def test_grouped_comparison_ratios_are_computed_independently_per_side():
    margin = deterministic_sql(
        "Compara el margen bruto por marca de noviembre de 2025 "
        "contra noviembre de 2024."
    )
    assert margin is not None
    assert "GROUP BY marca" in margin
    assert margin.count("NULLIF(SUM(CASE") == 2
    rows = _query(
        "Compara el margen bruto por marca de noviembre de 2025 "
        "contra noviembre de 2024."
    )
    sika = next(row for row in rows if row["clave"] == "SIKA")
    assert sika["valor_a"] == pytest.approx(0.4)
    assert sika["valor_b"] == pytest.approx(0.5)

    ticket = deterministic_sql(
        "Compara el ticket promedio con IVA por categoría entre FED y FET "
        "en noviembre de 2025."
    )
    assert ticket is not None
    assert "GROUP BY categoria" in ticket
    assert ticket.count("COUNT(DISTINCT CASE") == 2
    assert "NULLIF(COUNT(DISTINCT CASE" in ticket


def test_ungrouped_ratio_comparisons_preserve_ratio_definition():
    margin = deterministic_sql(
        "Compara el margen bruto de noviembre de 2025 contra noviembre de 2024."
    )
    assert margin is not None
    assert margin.count("NULLIF(SUM(CASE") == 2
    assert "valor_a" in margin and "valor_b" in margin
    ticket = deterministic_sql(
        "Compara el ticket promedio sin IVA entre FED y FET en noviembre de 2025."
    )
    assert ticket is not None
    assert ticket.count("NULLIF(COUNT(DISTINCT CASE") == 2
    assert "TotalSinIva" in ticket
