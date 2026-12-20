"""Extended deterministic SQL covers proven catalog intents without a model."""

import re
import sqlite3
from datetime import date

import pytest
import sqlglot

from business_analyzer.ai.bi_api import ask_nl
from business_analyzer.ai.capability import (
    classify_business_capability,
    definitional_answer,
)
from business_analyzer.ai.deterministic_sql import deterministic_sql
from business_analyzer.bi_acceptance.catalog import questions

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

ROWS = [
    (
        "2026-11-05",
        "FED",
        "D1",
        100,
        119,
        60,
        2,
        "M1",
        "P1",
        "A1",
        "GEN",
        "V1",
        "C1",
        "CatA",
        "Sub1",
    ),
    (
        "2026-11-15",
        "FET",
        "D2",
        50,
        59.5,
        50,
        1,
        "M2",
        "P2",
        "A2",
        "GEN",
        "V2",
        "C1",
        "CatB",
        "Sub2",
    ),
    (
        "2026-11-15",
        "FED",
        "D3",
        -20,
        -23.8,
        -10,
        -1,
        "M1",
        "P1",
        "A1",
        "GEN",
        "V1",
        "C2",
        "",
        "Sub1",
    ),
    (
        "2025-11-15",
        "FED",
        "D4",
        80,
        95.2,
        40,
        2,
        "M1",
        "P1",
        "A1",
        "GEN",
        "V1",
        "C3",
        "CatA",
        "Sub1",
    ),
    (
        "2026-11-08",
        "FET",
        "D5",
        30,
        35.7,
        10,
        1,
        "M2",
        "P2",
        "A2",
        "GEN",
        "V2",
        "C3",
        "CatB",
        "Sub2",
    ),
]


def _connection():
    conn = sqlite3.connect(":memory:")
    conn.execute(SCHEMA)
    conn.executemany(
        "INSERT INTO banco_datos VALUES (" + ",".join("?" * 15) + ")",
        ROWS,
    )
    conn.commit()
    return conn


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
    return text


def _query(question: str):
    sql = deterministic_sql(question)
    assert sql is not None, question
    conn = _connection()
    cursor = conn.execute(_sqlite_sql(sql))
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _scalar(question: str):
    rows = _query(question)
    assert len(rows) == 1
    return rows[0]["valor"]


@pytest.fixture(autouse=True)
def _freeze(monkeypatch):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: TODAY,
    )


def test_catalog_expected_answers_are_deterministic_and_refusals_unified():
    covered = 0
    for item in questions():
        question = item["question"]
        comparison = item["comparison"]
        if comparison in {"unsupported", "ambiguous", "unavailable"}:
            from business_analyzer.ai.capability import preflight_question

            pf = preflight_question(question)
            assert pf is not None and pf["ok"] is False, item["id"]
            assert pf["failure_kind"] == item.get("expect_failure"), item["id"]
            continue
        if definitional_answer(question):
            covered += 1
            continue
        assert classify_business_capability(question) is None, item["id"]
        assert deterministic_sql(question) is not None, item["id"]
        covered += 1
    assert covered == 448


def test_extended_sql_parses_as_tsql():
    for item in questions():
        if item["comparison"] in {"unsupported", "ambiguous", "unavailable"}:
            continue
        if definitional_answer(item["question"]):
            continue
        sql = deterministic_sql(item["question"])
        assert sql is not None
        sqlglot.parse_one(sql, read="tsql")


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("¿Cuál fue el costo de ventas en noviembre de 2026?", 110),
        ("¿Cuál fue la cantidad neta vendida en noviembre de 2026?", 3),
        ("¿Cuál fue la utilidad bruta en noviembre de 2026?", 50),
        ("¿Cuánto IVA hubo en las ventas de noviembre de 2026?", 30.4),
        ("¿Cuál fue el total de ventas sin IVA en el año 2025?", 80),
        (
            "¿Cuál fue el total de ventas sin IVA entre el 2 y el 8 de "
            "noviembre de 2026?",
            130,
        ),
        ("¿Cuántos documentos de venta hubo en noviembre de 2026?", 4),
        (
            "¿Cuántas categorías distintas tuvieron venta en noviembre de 2026?",
            2,
        ),
        (
            "¿Cuál fue la venta sin IVA sin categoría informada en "
            "noviembre de 2026?",
            -20,
        ),
        (
            "¿Cuál fue la venta sin IVA solo con cantidades positivas en "
            "noviembre de 2026?",
            180,
        ),
        ("¿Cuántos vendedores distintos facturaron en noviembre de 2026?", 2),
        (
            "¿Cuántos clientes compraron en al menos dos documentos en "
            "noviembre de 2026?",
            1,
        ),
        (
            "¿Cuál fue el valor sin IVA de las líneas con cantidad negativa "
            "en noviembre de 2026?",
            -20,
        ),
    ],
)
def test_extended_scalar_values(question, expected):
    value = _scalar(question)
    assert value == pytest.approx(expected)


def test_extended_grouped_and_comparison_values():
    grouped = _query(
        "¿Cuál fue la utilidad bruta de cada sucursal en noviembre de 2026?"
    )
    assert {row["clave"]: row["valor"] for row in grouped} == {
        "FED": 30,
        "FET": 20,
    }
    pair = _query(
        "Compara la utilidad bruta de noviembre de 2026 contra noviembre de 2025."
    )[0]
    assert pair["valor_a"] == pytest.approx(50)
    assert pair["valor_b"] == pytest.approx(40)
    branch_pair = _query(
        "Compara la venta sin IVA de noviembre de 2026 entre Almacén "
        "Principal y Calle 5."
    )[0]
    assert branch_pair["valor_a"] == pytest.approx(80)
    assert branch_pair["valor_b"] == pytest.approx(80)


def test_extended_deterministic_path_runs_through_ask_nl_fallback():
    class _DB:
        def __init__(self):
            self.sql = []

        def execute_readonly_query(self, sql, timeout=None):
            self.sql.append(sql)
            conn = _connection()
            cursor = conn.execute(_sqlite_sql(sql))
            names = [item[0] for item in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]

    class _Engine:
        def __init__(self):
            self.db = _DB()
            self.calls = 0

        def generate_sql(self, *, question="", **_kwargs):
            self.calls += 1
            return deterministic_sql(question)

    engine = _Engine()
    result = ask_nl("¿Cuál fue la utilidad bruta en noviembre de 2026?", vn=engine)
    assert result["ok"] is True
    assert result["rows"][0]["valor"] == pytest.approx(50)
    assert len(engine.db.sql) == 1
    assert "DocumentosCodigo NOT IN" in engine.db.sql[0]
