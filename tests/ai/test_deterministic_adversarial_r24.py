"""Adversarial qualifier, metric, tax, and branch checks outside the catalog."""

import re
import sqlite3
from datetime import date

import pytest

from business_analyzer.ai.deterministic_sql import deterministic_sql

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
    cursor = conn.execute(_sqlite_sql(sql))
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


@pytest.fixture(autouse=True)
def _freeze(monkeypatch):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: TODAY,
    )


def test_monthly_preserves_con_iva_metric():
    rows = _query("¿Cuánto vendimos con IVA cada mes de 2025 hasta junio?")
    values = {row["clave"]: row["valor"] for row in rows}
    assert values["1"] == pytest.approx(119)
    assert values["6"] == pytest.approx(95.2)


def test_monthly_preserves_costo_metric():
    rows = _query("¿Cuál fue el costo cada mes de 2025 hasta junio?")
    values = {row["clave"]: row["valor"] for row in rows}
    assert values["1"] == pytest.approx(60)
    assert values["6"] == pytest.approx(60)


def test_monthly_preserves_branch_filter():
    rows = _query(
        "¿Cuáles fueron las ventas sin IVA de la sucursal FEF "
        "cada mes de 2025 hasta junio?"
    )
    values = {row["clave"]: row["valor"] for row in rows}
    assert values == {"6": pytest.approx(50)}


def test_monthly_preserves_branch_with_cost_metric():
    sql = deterministic_sql(
        "¿Cuál fue el costo cada mes de 2025 hasta junio de la sucursal FEF?"
    )
    assert sql is not None
    assert "SUM(ValorCosto)" in sql
    assert "DocumentosCodigo = 'FEF'" in sql


def test_three_branch_comparison_is_rejected_not_truncated():
    assert (
        deterministic_sql(
            "Compara las ventas sin IVA entre FED, FEF y FET en noviembre de 2025."
        )
        is None
    )
    assert (
        deterministic_sql(
            "Compara las ventas sin IVA de Almacén Principal, Calle 5 y "
            "Sika Center en noviembre de 2025."
        )
        is None
    )


def test_two_branch_comparison_preserves_utility_metric_and_pair():
    rows = _query(
        "Compara la utilidad bruta entre Almacén Principal y Calle 5 "
        "en noviembre de 2025."
    )
    assert len(rows) == 1
    assert rows[0]["valor_a"] == pytest.approx(40)
    assert rows[0]["valor_b"] == pytest.approx(40)


def test_negated_branch_is_not_flipped_to_positive_filter():
    assert (
        deterministic_sql("Venta sin IVA sin la sucursal FEF en noviembre de 2025")
        is None
    )


def test_unsupported_metric_tax_combination_is_rejected():
    assert (
        deterministic_sql("¿Cuál fue el costo de ventas con IVA en noviembre de 2025?")
        is None
    )
    assert (
        deterministic_sql("Venta sin IVA y costo cada mes de 2025 hasta junio") is None
    )


def test_structured_groupings_and_rankings_preserve_metric_and_branch():
    grouped = _query(
        "¿Cuál fue el costo de ventas de cada sucursal en noviembre de 2025?"
    )
    values = {row["clave"]: row["valor"] for row in grouped}
    assert values == {"FED": 60, "FET": 10, "FEF": 30}

    category_sql = deterministic_sql(
        "¿Cuáles fueron las tres categorías con mayor venta con IVA "
        "en noviembre de 2025?"
    )
    assert category_sql is not None
    assert "SUM(TotalMasIva)" in category_sql

    supplier_sql = deterministic_sql(
        "¿Cuáles son los cinco proveedores con mayor venta sin IVA "
        "de la sucursal FEF en noviembre de 2025?"
    )
    assert supplier_sql is not None
    assert "SUM(TotalSinIva)" in supplier_sql
    assert "DocumentosCodigo = 'FEF'" in supplier_sql
