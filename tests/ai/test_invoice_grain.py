"""Exercise invoice results with multiple lines and overlapping numbering."""

import sqlite3
from unittest.mock import MagicMock

import pytest

from business_analyzer.ai.base import AIVanna
from business_analyzer.ai.bi_api import prepare_ask_sql
from business_analyzer.ai.training import get_phase1_training_examples


def _bare_vanna() -> AIVanna:
    vn = object.__new__(AIVanna)
    vn._init_manager_report_context()
    return vn


@pytest.mark.parametrize("prepared", [False, True])
def test_invoice_count_and_ticket_are_per_type_and_number(prepared):
    vn = _bare_vanna()
    vn._query_cache = MagicMock()
    vn._query_cache.get.return_value = (
        "SELECT COUNT(*) AS Numero_Documentos, AVG(TotalMasIva) FROM banco_datos "
        "WHERE DocumentosCodigo IN ('FED', 'FEF', 'FET')"
    )
    question = "Ventas por tipo de documento en noviembre de 2025"
    sql = vn.generate_sql(question)
    vn._query_cache.set.assert_called_with(question, sql)
    if prepared:
        sql = prepare_ask_sql(sql)
    conn = sqlite3.connect(":memory:")
    try:
        conn.create_function("YEAR", 1, lambda d: int(d[:4]))
        conn.create_function("MONTH", 1, lambda d: int(d[5:7]))
        conn.executescript(
            """
            CREATE TABLE banco_datos (DocumentosCodigo TEXT, NumeroDocumento INT,
                Fecha TEXT, TotalMasIva REAL, TotalSinIva REAL, ValorCosto REAL);
            INSERT INTO banco_datos VALUES
                ('FED',1,'2025-11-01',10,9,4),
                ('FED',1,'2025-11-01',10,9,4),
                ('FED',2,'2025-11-02',5,4,2),
                ('FET',1,'2025-11-01',7,6,4),
                ('FEF',1,'2025-11-01',3,3,1),
                ('FED',3,'2024-11-02',900,900,0),
                ('FED',4,'2025-10-02',900,900,0),
                ('DVD',5,'2025-11-02',-30,-30,0),
                ('XY',6,'2025-11-02',900,900,0);
        """
        )
        assert {row[0]: row[2:] for row in conn.execute(sql)} == {
            "FED": (2, 25, 12, 12.5),
            "FET": (1, 7, 2, 7),
            "FEF": (1, 3, 2, 3),
        }
    finally:
        conn.close()


def test_document_training_uses_the_live_template():
    examples = dict(get_phase1_training_examples())
    assert examples["Comparación de ventas por tipo de documento"] == (
        AIVanna._document_type_sales_sql_template()
    )


def test_readonly_unnamed_aggregate_keeps_all_columns(monkeypatch):
    from business_analyzer.core import database

    monkeypatch.setattr(database, "PYMSSQL_AVAILABLE", True)
    db = MagicMock()
    conn = db._open_ephemeral_connection.return_value
    cursor = conn.cursor.return_value
    cursor.description = [("",), ("resultado_1",), ("saldo",), ("saldo",)]
    cursor.__iter__.return_value = [(-85, 2, 3, 4)]
    query = "SELECT SUM(TotalMasIva), 2 AS resultado_1, 3 AS saldo, 4 AS saldo FROM banco_datos"
    assert database.Database.execute_readonly_query(db, query, timeout=10) == [
        {"resultado_1_": -85, "resultado_1": 2, "saldo": 3, "resultado_4": 4}
    ]
    conn.cursor.assert_called_once_with()
    cursor.execute.assert_called_once_with(query, None)
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()


@pytest.mark.parametrize(
    "branch", ["Almacén principal", "Almacen principal", "sede Almacén"]
)
def test_named_store_routes_to_fed_unless_j3_explicit(branch):
    question = f"Ventas por mes de {branch} en 2026"
    vn = _bare_vanna()
    vn._query_cache = MagicMock()
    vn._query_cache.get.return_value = "SELECT VentaID FROM InvVentas"
    sql = vn.generate_sql(question)
    assert "DocumentosCodigo = 'FED'" in sql
    assert "COUNT(DISTINCT NumeroDocumento)" in sql
    assert "YEAR(Fecha) = 2026" in sql
    assert vn._is_j3system_warehouse_question("J3System " + question)
    assert vn._is_j3system_warehouse_question("Ventas por bodega")
