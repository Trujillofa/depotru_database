"""R26 independent semantics and systematic metric/aggregation/tax coverage."""

from __future__ import annotations

import re
import sqlite3
from datetime import date

import pytest
import sqlglot

from business_analyzer.ai.capability import preflight_question
from business_analyzer.ai.deterministic_sql import (
    _parse_aggregate_semantics,
    deterministic_sql,
    route_deterministic,
)

TODAY = date(2026, 12, 17)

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
    AlmacenCodigo TEXT,
    vendedor_codigo TEXT,
    TercerosID TEXT,
    categoria TEXT,
    subcategoria TEXT
)
"""

# Two lines share document FED 1 in January; returns use a non-invoice series.
ROWS = [
    (
        "2025-01-10",
        "FED",
        "J1",
        100,
        119,
        60,
        2,
        "M1",
        "P1",
        "A1",
        "G1",
        "V1",
        "C1",
        "CatA",
        "S1",
    ),
    (
        "2025-01-10",
        "FED",
        "J1",
        50,
        59.5,
        20,
        1,
        "M1",
        "P1",
        "A1",
        "G1",
        "V1",
        "C1",
        "CatA",
        "S1",
    ),
    (
        "2025-01-12",
        "FEF",
        "J2",
        30,
        35.7,
        10,
        1,
        "M2",
        "P2",
        "A2",
        "G1",
        "V1",
        "C2",
        "CatB",
        "S2",
    ),
    (
        "2025-01-15",
        "DVE",
        "R1",
        -10,
        -12,
        0,
        -1,
        "M2",
        "P2",
        "A2",
        "G1",
        "V1",
        "C3",
        "CatB",
        "S2",
    ),
    (
        "2025-06-10",
        "FET",
        "J3",
        40,
        47.6,
        15,
        2,
        "M2",
        "P2",
        "A2",
        "G1",
        "V1",
        "C2",
        "CatA",
        "S1",
    ),
    (
        "2025-11-05",
        "FED",
        "N1",
        80,
        95.2,
        30,
        2,
        "M1",
        "P1",
        "A1",
        "G1",
        "V1",
        "C1",
        "CatA",
        "S1",
    ),
    (
        "2025-11-07",
        "FEF",
        "N2",
        20,
        23.8,
        10,
        1,
        "M2",
        "P2",
        "A2",
        "G1",
        "V1",
        "C2",
        "CatB",
        "S2",
    ),
]


def _sqlite_sql(sql: str) -> str:
    text = re.sub(r"(?i)\bSELECT\s+TOP\s+\(?\s*\d+\s*\)?", "SELECT ", sql)
    text = re.sub(
        r"(?i)\b(decimal|numeric)\s*\(\s*\d+\s*,\s*\d+\s*\)",
        "REAL",
        text,
    )
    text = re.sub(
        r"(?i)CONCAT\(([^,]+),\s*'([^']*)',\s*([^)]+)\)",
        r"(\1 || '\2' || \3)",
        text,
    )
    text = text.replace(
        "CONVERT(varchar(40), vendedor_codigo)",
        "CAST(vendedor_codigo AS TEXT)",
    )
    return text.replace("MONTH(Fecha)", "CAST(strftime('%m', Fecha) AS INTEGER)")


def _query(question: str):
    sql = deterministic_sql(question)
    assert sql is not None, question
    conn = sqlite3.connect(":memory:")
    conn.execute(SCHEMA)
    conn.executemany(
        "INSERT INTO banco_datos VALUES (" + ",".join("?" * 15) + ")",
        ROWS,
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


def test_semantic_axes_are_parsed_independently_before_generation():
    count = _parse_aggregate_semantics(
        "cual fue el numero de ventas sin iva cada mes de 2025 hasta junio"
    )
    assert count is not None
    assert (count.aggregation, count.metrics, count.tax, count.conflict) == (
        "count",
        ("sales",),
        "sin_iva",
        False,
    )

    mixed = _parse_aggregate_semantics(
        "promedio diario de ventas y costo cada mes de 2025 hasta junio"
    )
    assert mixed is not None
    assert mixed.metrics == ("sales", "cost")
    assert mixed.aggregation == "daily_average"
    assert mixed.conflict is True

    ticket_cost = _parse_aggregate_semantics(
        "ticket promedio de costo con iva cada mes de 2025 hasta junio"
    )
    assert ticket_cost is not None
    assert ticket_cost.metrics == ("cost",)
    assert ticket_cost.tax == "con_iva"
    assert ticket_cost.aggregation == "ticket"
    assert ticket_cost.conflict is True

    profit_sin = _parse_aggregate_semantics(
        "utilidad bruta sin iva cada mes de 2025 hasta junio"
    )
    assert profit_sin is not None
    assert (profit_sin.metrics, profit_sin.tax, profit_sin.conflict) == (
        ("profit",),
        "sin_iva",
        False,
    )


@pytest.mark.parametrize(
    "question",
    [
        "¿Cuál fue el número de ventas sin IVA cada mes de 2025 hasta junio?",
        "¿Cuántas ventas sin IVA hubo cada mes de 2025 hasta junio?",
        "¿Cuántas ventas con IVA hubo cada mes de 2025 hasta junio?",
    ],
)
def test_reviewer_sales_count_questions_return_distinct_document_counts(question):
    route = route_deterministic(question)
    assert route.kind == "sql", question
    sql = route.sql or ""
    lower = sql.lower()
    assert "count(distinct" in lower
    assert "sum(" not in lower
    assert "concat(documentoscodigo, ':', numerodocumento)" in lower
    assert "totalsiniva is not null" in lower or "totalmasiva is not null" in lower
    sqlglot.parse_one(sql, read="tsql")
    rows = {str(row["clave"]): row["valor"] for row in _query(question)}
    assert rows == {"1": 2, "6": 1}


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("¿Cuál fue el número de ventas sin IVA en noviembre de 2025?", 2),
        ("¿Cuántas ventas sin IVA hubo en noviembre de 2025?", 2),
        ("¿Cuántas ventas sin IVA hubo en el año 2025?", 5),
        ("¿Cuántas facturas hubo en noviembre de 2025?", 2),
        ("¿Cuántos documentos hubo en noviembre de 2025?", 2),
        ("¿Cuántos documentos de venta hubo en noviembre de 2025?", 2),
        ("¿Cuántos documentos hubo cada mes de 2025 hasta junio?", [3, 1]),
        ("¿Cuántas facturas hubo cada mes de 2025 hasta junio?", [2, 1]),
    ],
)
def test_count_entities_remain_distinct_and_executable(question, expected):
    route = route_deterministic(question)
    assert route.kind == "sql", question
    lower = (route.sql or "").lower()
    assert "count(distinct" in lower
    assert "sum(" not in lower
    rows = _query(question)
    assert isinstance(rows, list) and rows
    if isinstance(expected, list):
        assert [int(row["valor"]) for row in rows] == expected
    else:
        assert rows[0]["valor"] == expected


@pytest.mark.parametrize(
    "question",
    [
        "¿Cuál fue el promedio diario de ventas y costo cada mes de 2025 hasta junio?",
        "¿Cuál fue el ticket promedio de costo con IVA cada mes de 2025 hasta junio?",
        "¿Cuál fue el ticket promedio de costo en noviembre de 2025?",
        "¿Cuál fue el promedio diario de ventas y costo en noviembre de 2025?",
        "¿Cuál fue el promedio diario de costo con IVA cada mes de 2025 hasta junio?",
        "¿Cuál fue el costo mensual con IVA?",
        "¿Cuál fue la utilidad bruta con IVA cada mes de 2025 hasta junio?",
        "¿Cuál fue el margen bruto con IVA cada mes de 2025 hasta junio?",
        "¿Cuál fue la cantidad neta vendida con IVA cada mes de 2025 hasta junio?",
        "¿Cuántos documentos con IVA hubo cada mes de 2025 hasta junio?",
    ],
)
def test_reviewer_mixed_metric_questions_are_refused_before_sql(question):
    assert deterministic_sql(question) is None
    route = route_deterministic(question)
    assert route.kind == "refusal", question
    assert route.sql is None
    assert route.failure_kind in {"unsupported", "ambiguous"}
    preflight = preflight_question(question)
    assert preflight is not None
    assert preflight["ok"] is False
    assert preflight["failure_kind"] == route.failure_kind
    assert preflight["sql"] is None


SINGLE_PERIODS = (
    "en noviembre de 2025",
    "en el año 2025",
    "cada mes de 2025 hasta junio",
)
SUM_METRICS = (
    ("ventas sin IVA", "sum(totalsiniva)"),
    ("ventas con IVA", "sum(totalmasiva)"),
    ("costo", "sum(valorcosto)"),
    ("utilidad bruta", "totalsiniva - valorcosto"),
    ("utilidad bruta sin IVA", "totalsiniva - valorcosto"),
    ("margen bruto", "nullif(sum(totalsiniva), 0)"),
    ("margen bruto sin IVA", "nullif(sum(totalsiniva), 0)"),
    ("IVA", "totalmasiva - totalsiniva"),
    ("cantidad neta vendida", "sum(cantidad)"),
)


@pytest.mark.parametrize(
    ("question", "fragment"),
    [
        (f"{phrase} {period}", fragment)
        for phrase, fragment in SUM_METRICS
        for period in SINGLE_PERIODS
    ],
)
def test_systematic_sum_metric_tax_period_matrix(question, fragment):
    route = route_deterministic(question)
    assert route.kind == "sql", question
    assert fragment in (route.sql or "").lower()
    assert "count(distinct" not in (route.sql or "").lower()
    rows = _query(question)
    assert rows
    if question.startswith("ventas con IVA"):
        assert "sum(totalsiniva)" not in (route.sql or "").lower()
    if question.startswith(("costo", "utilidad bruta")):
        assert "totalmasiva" not in (route.sql or "").lower()


@pytest.mark.parametrize(
    ("phrase", "fragment"),
    [
        ("promedio diario de ventas", "sum(totalmasiva)"),
        ("promedio diario de ventas con IVA", "sum(totalmasiva)"),
        ("promedio diario de ventas sin IVA", "sum(totalsiniva)"),
        ("promedio diario de costo", "sum(valorcosto)"),
        ("promedio diario de utilidad bruta", "totalsiniva - valorcosto"),
        ("promedio diario de IVA", "totalmasiva - totalsiniva"),
        ("promedio diario de cantidad neta vendida", "sum(cantidad)"),
    ],
)
def test_systematic_daily_average_matrix(phrase, fragment):
    question = f"{phrase} cada mes de 2025 hasta junio"
    route = route_deterministic(question)
    assert route.kind == "sql", question
    lower = (route.sql or "").lower()
    assert "avg(" in lower
    assert fragment in lower
    rows = _query(question)
    assert rows
    if "con IVA" in phrase:
        assert "sum(totalsiniva)" not in lower


@pytest.mark.parametrize(
    ("question", "column"),
    [
        ("Ticket promedio de ventas cada mes de 2025 hasta junio", "sum(totalmasiva)"),
        (
            "Ticket promedio de ventas con IVA cada mes de 2025 hasta junio",
            "sum(totalmasiva)",
        ),
        (
            "Ticket promedio de ventas sin IVA cada mes de 2025 hasta junio",
            "sum(totalsiniva)",
        ),
        ("Ticket promedio sin IVA en noviembre de 2025", "sum(totalsiniva)"),
        ("Ticket promedio con IVA en noviembre de 2025", "sum(totalmasiva)"),
        ("Ticket promedio sin IVA en el año 2025", "sum(totalsiniva)"),
    ],
)
def test_systematic_ticket_matrix(question, column):
    route = route_deterministic(question)
    assert route.kind == "sql", question
    lower = (route.sql or "").lower()
    assert column in lower
    assert "count(distinct" in lower
    assert "nullif(" in lower
    rows = _query(question)
    assert rows


@pytest.mark.parametrize(
    "question",
    [
        f"numero de {entity}{tax} {period}"
        for entity in ("ventas", "facturas")
        for tax in ("", " sin IVA", " con IVA")
        for period in SINGLE_PERIODS
    ]
    + [f"numero de documentos {period}" for period in SINGLE_PERIODS],
)
def test_systematic_count_matrix(question):
    route = route_deterministic(f"¿Cual fue el {question}?")
    assert route.kind == "sql", question
    lower = (route.sql or "").lower()
    assert "count(distinct" in lower
    assert "sum(" not in lower
    rows = _query(f"¿Cual fue el {question}?")
    assert rows


REFUSAL_CASES = [
    # tax/metric conflicts
    "costo sin IVA en noviembre de 2025",
    "costo con IVA en noviembre de 2025",
    "costo sin IVA cada mes de 2025 hasta junio",
    "costo con IVA cada mes de 2025 hasta junio",
    "utilidad bruta con IVA en noviembre de 2025",
    "utilidad bruta con IVA cada mes de 2025 hasta junio",
    "margen bruto con IVA en noviembre de 2025",
    "margen bruto con IVA cada mes de 2025 hasta junio",
    "cantidad neta vendida con IVA en noviembre de 2025",
    "cantidad neta vendida con IVA cada mes de 2025 hasta junio",
    "ventas sin IVA y con IVA en noviembre de 2025",
    "ventas sin IVA y con IVA cada mes de 2025 hasta junio",
    "IVA con IVA en noviembre de 2025",
    # mixed metric combinations across aggregation shapes
    "ventas y costo en noviembre de 2025",
    "ventas y costo cada mes de 2025 hasta junio",
    "promedio diario de ventas y costo cada mes de 2025 hasta junio",
    "promedio diario de ventas y costo en noviembre de 2025",
    "promedio diario de utilidad y costo cada mes de 2025 hasta junio",
    "ticket promedio de costo con IVA cada mes de 2025 hasta junio",
    "ticket promedio de costo en noviembre de 2025",
    "ticket promedio de utilidad sin IVA cada mes de 2025 hasta junio",
    "margen de ventas en noviembre de 2025",
    "margen de ventas cada mes de 2025 hasta junio",
    "utilidad de ventas en noviembre de 2025",
    # count/tax conflicts and document entity conflicts
    "cuantos documentos sin IVA hubo en noviembre de 2025",
    "cuantos documentos con IVA hubo en noviembre de 2025",
    "cuantos documentos sin IVA hubo en el año 2025",
    "cuantos documentos con IVA hubo cada mes de 2025 hasta junio",
    # unsupported averages/min-max and non-monthly daily/ticket shapes
    "promedio de ventas sin IVA en noviembre de 2025",
    "promedio de ventas sin IVA cada mes de 2025 hasta junio",
    "promedio de costo en noviembre de 2025",
    "promedio de utilidad bruta cada mes de 2025 hasta junio",
    "minimo de ventas sin IVA en noviembre de 2025",
    "maximo de costo cada mes de 2025 hasta junio",
    "promedio diario de ventas en noviembre de 2025",
    "promedio diario de margen bruto cada mes de 2025 hasta junio",
]


@pytest.mark.parametrize(
    "question",
    REFUSAL_CASES,
)
def test_systematic_refusal_matrix_never_returns_sql(question):
    assert deterministic_sql(question) is None
    route = route_deterministic(question)
    assert route.kind == "refusal", question
    assert route.sql is None
    assert route.failure_kind in {"unsupported", "ambiguous"}
    preflight = preflight_question(question)
    assert preflight is not None
    assert preflight["ok"] is False
    assert preflight["sql"] is None
