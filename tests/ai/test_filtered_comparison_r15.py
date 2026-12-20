"""Filtered comparisons must apply every predicate to every period."""

import re
import sqlite3
from datetime import date

import pytest

from business_analyzer.ai.bi_api import ask_nl
from business_analyzer.ai.deterministic_sql import deterministic_sql

TODAY = date(2026, 12, 17)
QUESTION = "Compara ventas sin IVA de Calle 5 en noviembre 2026 contra noviembre 2025."


class _Engine:
    def __init__(self, database):
        self.db = database

    def generate_sql(self, *, question="", **_kwargs):
        return deterministic_sql(question)


def _database(rows):
    connection = sqlite3.connect(":memory:")
    connection.execute(
        """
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
            TercerosID TEXT
        )
        """
    )
    connection.executemany(
        """
        INSERT INTO banco_datos VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        )
        """,
        rows,
    )
    connection.commit()

    class _DB:
        def __init__(self):
            self.sql = []

        def execute_readonly_query(self, sql, timeout=None):
            del timeout
            self.sql.append(sql)
            adapted = _sqlite_sql(sql)
            cursor = connection.execute(adapted)
            names = [item[0] for item in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]

    return _DB()


def _sqlite_sql(sql: str) -> str:
    text = re.sub(r"(?i)\bSELECT\s+TOP\s+\(?\s*\d+\s*\)?", "SELECT ", sql, count=1)
    text = re.sub(
        r"(?i)\b(decimal|numeric)\s*\(\s*\d+\s*,\s*\d+\s*\)",
        "REAL",
        text,
    )
    return text


def _pair(sql, rows):
    database = _database(rows)
    found = database.execute_readonly_query(sql)
    return (found[0]["valor_a"], found[0]["valor_b"])


def _row(
    fecha,
    branch,
    amount,
    *,
    marca="OTHER",
    proveedor="ACME",
    sku="SKU1",
    warehouse="GEN",
    document="1",
    code=None,
):
    return (
        fecha,
        code or branch,
        document,
        amount,
        amount,
        0,
        1,
        marca,
        proveedor,
        sku,
        warehouse,
        "1",
        "T1",
    )


def _freeze(monkeypatch):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: TODAY,
    )


def test_unparenthesized_or_mixes_the_branch_into_one_period_only():
    rows = [
        _row("2026-11-15", "FET", 10),
        _row("2026-11-15", "FED", 90),
        _row("2025-11-15", "FET", 10),
        _row("2025-11-15", "FED", 90),
    ]
    broken = (
        "SELECT "
        "CAST(SUM(CASE WHEN Fecha >= '2026-11-01' AND Fecha < '2026-12-01' "
        "THEN TotalSinIva ELSE 0 END) AS REAL) AS valor_a, "
        "CAST(SUM(CASE WHEN Fecha >= '2025-11-01' AND Fecha < '2025-12-01' "
        "THEN TotalSinIva ELSE 0 END) AS REAL) AS valor_b "
        "FROM banco_datos WHERE "
        "(Fecha >= '2026-11-01' AND Fecha < '2026-12-01') OR "
        "(Fecha >= '2025-11-01' AND Fecha < '2025-12-01') "
        "AND DocumentosCodigo = 'FET'"
    )
    assert _pair(broken, rows) == (100, 10)


@pytest.mark.parametrize(
    ("question", "rows", "expected"),
    [
        (
            QUESTION,
            [
                _row("2026-11-15", "FET", 10),
                _row("2026-11-15", "FED", 90),
                _row("2025-11-15", "FET", 10),
                _row("2025-11-15", "FED", 90),
                _row("2026-11-15", "FET", 1000, code="XY", document="9"),
                _row("2025-11-15", "FET", 1000, code="XY", document="8"),
            ],
            (10, 10),
        ),
        (
            "Compara ventas sin IVA de la marca SIKA en octubre 2026 "
            "contra septiembre 2026",
            [
                _row("2026-10-02", "FET", 5, marca="SIKA"),
                _row("2026-10-02", "FET", 50, marca="OTHER"),
                _row("2026-09-02", "FED", 8, marca="SIKA"),
                _row("2026-09-02", "FED", 40, marca="OTHER"),
            ],
            (5, 8),
        ),
        (
            "Compara ventas sin IVA del proveedor ACME en noviembre 2024 "
            "contra noviembre 2026",
            [
                _row("2024-11-02", "FET", 6, proveedor="ACME"),
                _row("2024-11-02", "FET", 60, proveedor="OTRO"),
                _row("2026-11-02", "FED", 7, proveedor="ACME"),
                _row("2026-11-02", "FED", 70, proveedor="OTRO"),
            ],
            (6, 7),
        ),
        (
            "Compara ventas sin IVA del articulo ABC123 en enero 2026 "
            "contra febrero 2026",
            [
                _row("2026-01-04", "FET", 3, sku="ABC123"),
                _row("2026-01-04", "FET", 30, sku="OTHER"),
                _row("2026-02-04", "FED", 4, sku="ABC123"),
                _row("2026-02-04", "FED", 40, sku="OTHER"),
            ],
            (3, 4),
        ),
        (
            "Compara ventas sin IVA de la bodega FLO en marzo 2026 contra abril 2026",
            [
                _row("2026-03-04", "FET", 2, warehouse="FLO"),
                _row("2026-03-04", "FET", 20, warehouse="GEN"),
                _row("2026-04-04", "FED", 9, warehouse="FLO"),
                _row("2026-04-04", "FED", 90, warehouse="GEN"),
            ],
            (2, 9),
        ),
        (
            "Compara ventas sin IVA de Calle 5 de la marca SIKA en noviembre 2026 "
            "contra noviembre 2025",
            [
                _row("2026-11-08", "FET", 3, marca="SIKA"),
                _row("2026-11-08", "FET", 10, marca="OTHER"),
                _row("2026-11-08", "FED", 30, marca="SIKA"),
                _row("2025-11-08", "FET", 4, marca="SIKA"),
                _row("2025-11-08", "FET", 11, marca="OTHER"),
                _row("2025-11-08", "FED", 40, marca="SIKA"),
            ],
            (3, 4),
        ),
        (
            "Compara ventas sin IVA de Calle 5 en noviembre 2025 contra noviembre 2026",
            [
                _row("2026-11-15", "FET", 10),
                _row("2026-11-15", "FED", 90),
                _row("2025-11-15", "FET", 4),
                _row("2025-11-15", "FED", 80),
            ],
            (4, 10),
        ),
    ],
)
def test_filtered_comparison_matches_the_fixture(monkeypatch, question, rows, expected):
    _freeze(monkeypatch)
    raw = deterministic_sql(question)
    assert raw is not None
    assert _pair(raw, rows) == expected
    database = _database(rows)
    result = ask_nl(question, vn=_Engine(database))
    assert result["ok"] is True
    assert len(database.sql) == 1
    prepared = database.sql[0]
    assert _pair(prepared, rows) == expected
    assert result["rows"][0]["valor_a"] == expected[0]
    assert result["rows"][0]["valor_b"] == expected[1]
    for code in ("XY", "AS", "TS", "YX", "ISC"):
        assert code in prepared
