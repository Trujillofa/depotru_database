"""Invoice counts use commercial series and keep net sales signed."""

import re
import sqlite3
from datetime import date

from business_analyzer.ai.bi_api import ask_nl
from business_analyzer.ai.deterministic_sql import deterministic_sql

TODAY = date(2026, 12, 17)
COUNT_QUESTION = "¿Cuántas facturas hubo en noviembre 2026?"
TICKET_QUESTION = "Cuál es el ticket promedio sin IVA en noviembre de 2026"
NET_QUESTION = "Cuál es la venta neta sin IVA en noviembre de 2026"


class _Engine:
    def __init__(self, database):
        self.db = database

    def generate_sql(self, *, question="", **_kwargs):
        return deterministic_sql(question)


def _freeze(monkeypatch):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: TODAY,
    )


def _sqlite_sql(sql: str) -> str:
    text = re.sub(r"(?i)\bSELECT\s+TOP\s+\(?\s*\d+\s*\)?", "SELECT ", sql, count=1)
    text = re.sub(
        r"(?i)\b(decimal|numeric)\s*\(\s*\d+\s*,\s*\d+\s*\)",
        "REAL",
        text,
    )
    return re.sub(
        r"(?i)CONCAT\(([^,]+),\s*'([^']*)',\s*([^)]+)\)",
        r"(\1 || '\2' || \3)",
        text,
    )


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
            Cantidad REAL
        )
        """
    )
    connection.executemany(
        "INSERT INTO banco_datos VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    connection.commit()

    class _DB:
        def __init__(self):
            self.sql = []

        def execute_readonly_query(self, sql, timeout=None):
            del timeout
            self.sql.append(sql)
            cursor = connection.execute(_sqlite_sql(sql))
            names = [item[0] for item in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]

    return _DB()


def _row(code, number, amount, quantity, fecha="2026-11-15"):
    return (fecha, code, number, amount, amount, 0, quantity)


def _ask(monkeypatch, question, rows):
    _freeze(monkeypatch)
    database = _database(rows)
    result = ask_nl(question, vn=_Engine(database))
    return database, result


CODEX_FIXTURE = [
    _row("FET", "1", 10, 1),
    _row("FED", "1", 90, 1),
    _row("DVE", "1", -5, -1),
]


def test_unrestricted_document_count_includes_the_return():
    database = _database(CODEX_FIXTURE)
    rows = database.execute_readonly_query(
        "SELECT COUNT(DISTINCT CASE WHEN NumeroDocumento IS NOT NULL "
        "THEN CONCAT(DocumentosCodigo, ':', NumeroDocumento) END) AS valor "
        "FROM banco_datos WHERE Fecha >= '2026-11-01' AND Fecha < '2026-12-01' "
        "AND DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')"
    )
    assert rows[0]["valor"] == 3


def test_codex_invoice_fixture_counts_two_invoices(monkeypatch):
    database, result = _ask(monkeypatch, COUNT_QUESTION, CODEX_FIXTURE)
    assert result["ok"] is True
    assert result["rows"][0]["valor"] == 2
    assert "DocumentosCodigo IN ('FED', 'FEF', 'FET')" in result["sql"]
    assert "COUNT(DISTINCT" in result["sql"]
    assert len(database.sql) == 1
    raw = deterministic_sql(COUNT_QUESTION)
    assert raw is not None
    raw_db = _database(CODEX_FIXTURE)
    assert raw_db.execute_readonly_query(raw)[0]["valor"] == 2


def test_mixed_invoice_population(monkeypatch):
    rows = [
        _row("FED", "1", 10, 1),
        _row("FED", "1", 4, 1),
        _row("FEF", "1", 7, 1),
        _row("FET", "1", 8, 1),
        _row("FET", "2", 3, 1),
        _row("DVD", "9", -2, -1),
        _row("DVE", "8", -3, -1),
        _row("DVF", "7", -4, -1),
        _row("NCR", "6", 50, 1),
        _row("FED", None, 11, 1),
        _row("XY", "5", 1000, 1),
        _row("AS", "4", 1000, 1),
        _row("FET", "3", 6, 1, fecha="2026-10-15"),
    ]
    _database_handle, counted = _ask(monkeypatch, COUNT_QUESTION, rows)
    assert counted["ok"] is True
    assert counted["rows"][0]["valor"] == 4
    _database_handle, branch = _ask(
        monkeypatch,
        "¿Cuántas facturas hubo en Calle 5 en noviembre 2026?",
        rows,
    )
    assert branch["ok"] is True
    assert "DocumentosCodigo = 'FET'" in branch["sql"]
    assert branch["rows"][0]["valor"] == 2
    _database_handle, ticket = _ask(monkeypatch, TICKET_QUESTION, rows)
    assert ticket["ok"] is True
    assert "NUMERODOCUMENTO IS NULL" in ticket["sql"].upper()
    assert ticket["rows"][0]["valor"] == 8
    _database_handle, net = _ask(monkeypatch, NET_QUESTION, rows)
    assert net["ok"] is True
    assert net["rows"][0]["valor"] == 84
    assert "DocumentosCodigo IN ('FED', 'FEF', 'FET')" not in net["sql"]
