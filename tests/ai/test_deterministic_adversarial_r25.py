"""Independent R25 adversarial questions outside the permanent catalog."""

from __future__ import annotations

import re
import sqlite3
from datetime import date

import pytest
import sqlglot

from business_analyzer.ai import bi_api
from business_analyzer.ai.base import AIVanna
from business_analyzer.ai.capability import preflight_question
from business_analyzer.ai.deterministic_sql import (
    DeterministicRefusal,
    deterministic_sql,
    route_deterministic,
)
from business_analyzer.bi_acceptance.catalog import questions
from business_analyzer.bi_acceptance.compare import judge

TODAY = date(2025, 12, 17)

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
        "2025-06-10",
        "FEF",
        "J2",
        50,
        59.5,
        50,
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
        "2025-06-12",
        "FET",
        "J3",
        30,
        35.7,
        10,
        1,
        "M2",
        "P2",
        "A2",
        "G1",
        "V1",
        "C3",
        "CatA",
        "S1",
    ),
    (
        "2025-11-05",
        "FED",
        "N1",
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
        "2025-11-06",
        "FET",
        "N2",
        50,
        59.5,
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
        "2025-11-07",
        "FEF",
        "N3",
        70,
        83.3,
        30,
        1,
        "M1",
        "P1",
        "A1",
        "G1",
        "V1",
        "C3",
        "CatA",
        "S1",
    ),
]

SUPPORTED_QUESTIONS = [
    "Ventas totales de cada mes de 2025",
    "Ventas mensuales sin IVA de 2025",
    "Ventas mensuales con IVA de 2025",
    "Costo mensual de 2025",
    "Costo mensual de FEF de 2025",
    "Costo mensual de Sika Center de 2025",
    "Margen mensual de 2025",
    "Margen bruto mensual de 2025",
    "Ticket promedio mensual de 2025",
    "Ticket promedio mensual con IVA de 2025",
    "Ticket promedio mensual sin IVA de 2025",
    "Promedio diario de ventas de cada mes de 2025",
    "Promedio diario de ventas con IVA de cada mes de 2025",
    "Promedio diario de ventas sin IVA de cada mes de 2025",
    "Promedio diario de ventas de la sucursal FED de cada mes de 2025",
    "Ventas sin IVA cada mes de 2025 hasta junio",
    "Ventas con IVA cada mes de 2025 hasta junio",
    "Costo cada mes de 2025 hasta junio",
    "Ventas sin IVA de la sucursal FEF cada mes de 2025 hasta junio",
    "Margen bruto cada mes de 2025 hasta junio",
    "Ticket promedio sin IVA cada mes de 2025 hasta junio",
    "Promedio diario de ventas sin IVA cada mes de 2025 hasta junio",
    "Muestra la venta con IVA de cada mes de 2025 hasta junio.",
    "Compara las ventas sin IVA entre FED y FEF en noviembre de 2025.",
    "Compara el costo entre Almacén Principal y Calle 5 en noviembre de 2025.",
    "Compara la utilidad bruta entre Sika Center y Calle 5 en noviembre de 2025.",
    "Compara las ventas con IVA entre FED y FET en junio de 2025.",
    "Compara el número de documentos entre FED y FEF en noviembre de 2025.",
    "¿Cuál fue el costo de ventas de cada sucursal en noviembre de 2025?",
    "¿Cuál fue la venta con IVA de cada sucursal en junio de 2025?",
    "¿Cuál fue la utilidad bruta de cada categoría en noviembre de 2025?",
    "¿Cuáles son los tres productos con menor utilidad bruta en noviembre de 2025?",
    "¿Cuáles son los cinco proveedores con mayor venta con IVA en noviembre de 2025?",
    "¿Cuántos clientes compraron en al menos tres documentos en noviembre de 2025?",
    "¿Cuál es el conjunto anonimizado de clientes que compraron en la sucursal FEF en noviembre de 2025?",
    "¿Cuál fue el total de ventas sin IVA del 2 al 8 de noviembre de 2025?",
    "¿Cuántas líneas con cantidad negativa hubo en noviembre de 2025?",
    "¿Cuál fue el valor sin IVA devuelto en la sucursal FED en noviembre de 2025?",
    "Venta sin IVA de la marca SIKA en noviembre de 2025",
    "Costo de cada cliente en noviembre de 2025",
    "Ventas sin IVA de cada vendedor en noviembre de 2025",
    "Ventas sin IVA de cada producto en noviembre de 2025",
]

REFUSAL_QUESTIONS = [
    (
        "¿Cuál fue el promedio de ventas sin IVA cada mes de 2025 hasta junio?",
        "ambiguous",
    ),
    ("Promedio de ventas de cada mes", "ambiguous"),
    ("Promedio de ventas sin IVA en noviembre de 2025", "ambiguous"),
    ("Promedio del costo en noviembre de 2025", "ambiguous"),
    ("Promedio de utilidad de cada mes de 2025 hasta junio", "ambiguous"),
    ("Ventas mínimas de cada mes", "ambiguous"),
    ("Máximo de ventas sin IVA en noviembre de 2025", "ambiguous"),
    ("Costo promedio por sucursal en noviembre de 2025", "ambiguous"),
    ("¿Cuál es el margen mínimo mensual?", "ambiguous"),
    ("Costo máximo de cada mes de 2025 hasta junio", "ambiguous"),
    ("Promedio de ventas con IVA de cada mes de 2025 hasta junio", "ambiguous"),
    (
        "Compara las ventas sin IVA entre FED, FEF y FET en noviembre de 2025.",
        "unsupported",
    ),
    (
        "Compara las ventas con IVA entre Calle 5, Sika Center y Almacén Principal "
        "en junio de 2025.",
        "unsupported",
    ),
    ("Venta sin IVA y costo cada mes de 2025 hasta junio", "unsupported"),
    ("Venta con IVA y costo en noviembre de 2025", "unsupported"),
    ("Costo de ventas con IVA en noviembre de 2025", "unsupported"),
    ("Margen bruto con IVA en noviembre de 2025", "unsupported"),
    ("Ventas sin IVA y con IVA en noviembre de 2025", "unsupported"),
    ("Venta sin IVA sin la sucursal FEF en noviembre de 2025", "unsupported"),
    ("Costo sin el almacén principal en noviembre de 2025", "unsupported"),
    ("Ventas sin IVA de cada factura en noviembre de 2025", "unsupported"),
    ("Ventas sin IVA negativas en noviembre de 2025", "unsupported"),
    ("Margen con cantidades negativas en noviembre de 2025", "unsupported"),
    ("Ventas sin IVA de facturas individuales en noviembre de 2025", "unsupported"),
    (
        "Ventas sin IVA de la marca SIKA o del proveedor ACME en noviembre de 2025",
        "unsupported",
    ),
    (
        "Ventas sin IVA de la marca SIKA y de la marca PINTUCO en noviembre de 2025",
        "unsupported",
    ),
    ("Ventas sin IVA de cada mes en noviembre de 2025", "ambiguous"),
    ("Ticket promedio mensual con IVA y sin IVA", "unsupported"),
    ("Ventas sin IVA solo de facturas en noviembre de 2025", "unsupported"),
    ("Ventas sin IVA de las facturas en noviembre de 2025", "unsupported"),
    ("Valores negativos sin IVA en noviembre de 2025", "unsupported"),
    (
        "Ventas sin IVA del artículo ABC123 o del artículo XYZ999 en noviembre de 2025",
        "unsupported",
    ),
]


def _sqlite_sql(sql: str) -> str:
    text = re.sub(
        r"(?i),\s*MAX\((?:VendedorFactura|ArticulosNombre|TercerosNombres)\)\s+AS\s+nombre",
        "",
        sql,
    )
    text = re.sub(r"(?i)\bSELECT\s+TOP\s+\(?\s*\d+\s*\)?", "SELECT ", text)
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
    text = text.replace("MONTH(Fecha)", "CAST(strftime('%m', Fecha) AS INTEGER)")
    return text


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


def test_adversarial_suite_has_at_least_50_distinct_questions_outside_catalog():
    catalog_questions = {
        " ".join(item["question"].lower().split()) for item in questions()
    }
    all_questions = SUPPORTED_QUESTIONS + [item for item, _kind in REFUSAL_QUESTIONS]
    normalized = [" ".join(item.lower().split()) for item in all_questions]
    assert len(normalized) >= 50
    assert len(set(normalized)) == len(normalized)
    assert not any(item in catalog_questions for item in normalized)


@pytest.mark.parametrize("question", SUPPORTED_QUESTIONS)
def test_supported_adversarial_questions_route_to_valid_sql(question):
    route = route_deterministic(question)
    assert route.kind == "sql", question
    assert route.sql and route.failure_kind is None
    sqlglot.parse_one(route.sql, read="tsql")
    assert preflight_question(question) is None
    if "conjunto anonimizado" not in question.lower():
        rows = _query(question)
        assert isinstance(rows, list)


@pytest.mark.parametrize("question,kind", REFUSAL_QUESTIONS)
def test_refused_adversarial_questions_never_return_sql(question, kind):
    route = route_deterministic(question)
    assert route.kind == "refusal", question
    assert route.sql is None
    assert route.failure_kind == kind
    preflight = preflight_question(question)
    assert preflight is not None
    assert preflight["ok"] is False
    assert preflight["failure_kind"] == kind
    assert preflight["sql"] is None


def test_monthly_semantics_preserve_metrics_tax_and_branch():
    sales = {
        row["clave"]: row["valor"]
        for row in _query("Ventas totales de cada mes de 2025")
    }
    assert sales["1"] == pytest.approx(119)
    assert sales["6"] == pytest.approx(95.2)
    assert sales["11"] == pytest.approx(261.8)

    iva = {
        row["clave"]: row["valor"] for row in _query("Ventas mensuales con IVA de 2025")
    }
    assert iva["1"] == pytest.approx(119)
    assert iva["6"] == pytest.approx(95.2)
    assert iva["11"] == pytest.approx(261.8)

    cost = {
        row["clave"]: row["valor"] for row in _query("Costo mensual de FEF de 2025")
    }
    assert cost == {"6": pytest.approx(50), "11": pytest.approx(30)}

    margin = {
        row["clave"]: row["valor"] for row in _query("Margen bruto mensual de 2025")
    }
    assert margin["1"] == pytest.approx(0.4)
    assert margin["6"] == pytest.approx(0.25)
    assert margin["11"] == pytest.approx(120 / 220, rel=1e-4)

    ticket = {
        row["clave"]: row["valor"] for row in _query("Ticket promedio mensual de 2025")
    }
    assert ticket["1"] == pytest.approx(119)
    assert ticket["6"] == pytest.approx(95.2 / 2)
    assert ticket["11"] == pytest.approx(261.8 / 3, rel=1e-4)

    daily = {
        row["clave"]: row["valor"]
        for row in _query("Promedio diario de ventas sin IVA de cada mes de 2025")
    }
    assert daily["1"] == pytest.approx(100)
    assert daily["6"] == pytest.approx(40)
    assert daily["11"] == pytest.approx(220 / 3, rel=1e-4)


def test_monthly_range_preserves_branch_and_weighted_margin():
    branch = {
        row["clave"]: row["valor"]
        for row in _query(
            "Ventas sin IVA de la sucursal FEF cada mes de 2025 hasta junio"
        )
    }
    assert branch == {"6": pytest.approx(50)}
    margin = {
        row["clave"]: row["valor"]
        for row in _query("Margen bruto cada mes de 2025 hasta junio")
    }
    assert margin["1"] == pytest.approx(0.4)
    assert margin["6"] == pytest.approx(0.25)


def test_branch_comparison_preserves_cost_and_utility():
    cost = _query(
        "Compara el costo entre Almacén Principal y Calle 5 en noviembre de 2025"
    )
    assert cost == [{"valor_a": pytest.approx(60), "valor_b": pytest.approx(10)}]
    utility = _query(
        "Compara la utilidad bruta entre Sika Center y Calle 5 en noviembre de 2025"
    )
    assert utility == [{"valor_a": pytest.approx(40), "valor_b": pytest.approx(40)}]


def test_monthly_average_ambiguous_is_rejected_by_judge_as_clarification():
    question = "¿Cuál fue el promedio de ventas sin IVA cada mes de 2025 hasta junio?"
    payload = preflight_question(question)
    assert payload is not None
    verdict = judge("ambiguous", None, payload, expect_failure="ambiguous")
    assert verdict["passed"] is True


def test_rejected_questions_never_read_stale_cache_or_call_model():
    class ExplodingCache:
        def __init__(self):
            self.get_calls = 0
            self.set_calls = 0

        def get(self, _key):
            self.get_calls += 1
            return "SELECT 'stale two-branch result' AS valor_a, 1 AS valor_b"

        def set(self, _key, _value):
            self.set_calls += 1

    for question in (
        "Compara las ventas sin IVA entre FED, FEF y FET en noviembre de 2025.",
        "Promedio de ventas sin IVA cada mes de 2025 hasta junio",
        "Venta sin IVA y costo cada mes de 2025 hasta junio",
        "Ventas sin IVA de cada factura en noviembre de 2025",
    ):
        vn = object.__new__(AIVanna)
        vn._init_manager_report_context()
        vn._query_cache = ExplodingCache()
        vn.provider = "groq"
        with pytest.raises(DeterministicRefusal):
            AIVanna.generate_sql(vn, question)
        assert vn._query_cache.get_calls == 0
        assert vn._query_cache.set_calls == 0


def test_ask_nl_preflight_refusal_executes_no_sql_and_no_engine():
    class Engine:
        def __init__(self):
            self.calls = 0
            self.db_sql = []

        def generate_sql(self, **_kwargs):
            self.calls += 1
            raise AssertionError("model must not be invoked")

    for question, kind in (
        (
            "Compara las ventas sin IVA entre FED, FEF y FET en noviembre de 2025.",
            "unsupported",
        ),
        (
            "¿Cuál fue el promedio de ventas sin IVA cada mes de 2025 hasta junio?",
            "ambiguous",
        ),
        ("Venta sin IVA y costo cada mes de 2025 hasta junio", "unsupported"),
    ):
        engine = Engine()
        result = bi_api.ask_nl(question, vn=engine)
        assert result["ok"] is False
        assert result["failure_kind"] == kind
        assert engine.calls == 0
        assert engine.db_sql == []
