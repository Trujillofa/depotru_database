"""Tests for manager report intent routing in AIVanna."""

import contextvars
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import pytest

from business_analyzer.ai.base import AIVanna


@pytest.mark.parametrize(
    "question,expected",
    [
        ("Genera el informe mensual de mayo 2024", True),
        ("Quiero el reporte gerencial de ventas de 05/2024 en PDF", True),
        ("depotru-report mayo 2024", True),
        ("Genera el informe gerencial de Sika Center para mayo 2024", True),
        ("Top 10 clientes con mayor facturación", False),
        ("Ventas mensuales por categoría", False),
        ("Cuáles son las ventas de SIKA al mes?", False),
    ],
)
def test_is_manager_report_question(question, expected):
    assert AIVanna._is_manager_report_question(question) is expected


@pytest.mark.parametrize(
    "question,expected",
    [
        ("informe de mayo 2024", (2024, 5)),
        ("reporte gerencial 05/2024", (2024, 5)),
        ("informe mensual 2024-05", (2024, 5)),
        ("informe de junio", (pytest.approx(2026), 6)),
        ("informe mensual", None),
    ],
)
def test_parse_report_period(question, expected):
    result = AIVanna._parse_report_period(question)
    if expected is None:
        assert result is None
    else:
        year, month = result
        assert year == expected[0]
        assert month == expected[1]


@pytest.mark.parametrize(
    "question,expected",
    [
        ("informe en pdf de mayo 2024", "pdf"),
        ("informe json mayo 2024", "json"),
        ("informe de mayo 2024", "html"),
    ],
)
def test_parse_report_format(question, expected):
    assert AIVanna._parse_report_format(question) == expected


def _bare_vanna() -> AIVanna:
    vn = object.__new__(AIVanna)
    vn._init_manager_report_context()
    vn._query_cache = MagicMock()
    vn._query_cache.get.return_value = None
    vn.provider = "grok"
    return vn


def _constructed_vanna(monkeypatch) -> AIVanna:
    """Build a real AIVanna without provider, ChromaDB, or network setup."""
    from vanna.legacy.chromadb.chromadb_vector import ChromaDB_VectorStore
    from vanna.legacy.openai import OpenAI_Chat

    from business_analyzer.ai import base

    monkeypatch.setattr(
        ChromaDB_VectorStore, "__init__", lambda self, config=None: None
    )
    monkeypatch.setattr(
        OpenAI_Chat, "__init__", lambda self, client=None, config=None: None
    )
    monkeypatch.setattr(
        base,
        "create_ai_client",
        lambda provider=None: (object(), {"model": "test"}, "openai"),
    )
    return AIVanna()


def test_generate_sql_routes_manager_report_without_llm():
    vn = _bare_vanna()
    routed = {
        "status": "success",
        "message": "informe listo",
        "path": "/tmp/report_2024_05.html",
    }
    with patch.object(AIVanna, "route_manager_report_question", return_value=routed):
        sql = AIVanna.generate_sql(vn, "Genera el informe de mayo 2024")
    assert sql is None
    assert vn.pop_manager_report_result() == routed


def test_generate_sql_needs_period_prompt():
    vn = _bare_vanna()
    routed = {
        "status": "needs_period",
        "message": "necesito mes y año",
    }
    with patch.object(AIVanna, "route_manager_report_question", return_value=routed):
        sql = AIVanna.generate_sql(vn, "Genera el informe mensual gerencial")
    assert sql is None
    assert vn.pop_manager_report_result() == routed


def test_golden_sql_questions_not_routed_to_report():
    vn = _bare_vanna()
    with patch.object(
        AIVanna,
        "_top_customers_sql_template",
        return_value=(
            "SELECT TOP 10 TercerosNombres AS Cliente, "
            "SUM(TotalMasIva) AS Ventas FROM banco_datos "
            "GROUP BY TercerosNombres ORDER BY Ventas DESC"
        ),
    ):
        sql = AIVanna.generate_sql(vn, "Top 10 clientes con mayor facturación")
    assert "select" in sql.lower()
    assert vn.pop_manager_report_result() is None


def test_manager_report_result_is_isolated_across_threads():
    vn = _bare_vanna()
    barrier = threading.Barrier(2)

    def worker(marker: str):
        vn._set_manager_report_result({"status": "success", "marker": marker})
        barrier.wait(timeout=5)
        return vn.pop_manager_report_result()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, ("A", "B")))

    assert [result["marker"] for result in results] == ["A", "B"]


def test_manager_report_context_initialized_once_during_construction(monkeypatch):
    vn = _constructed_vanna(monkeypatch)
    var = vn.__dict__.get("_manager_report_ctx_var")
    assert isinstance(var, contextvars.ContextVar)

    barrier = threading.Barrier(2)

    def worker(marker: str):
        assert vn._manager_report_context() is var
        vn._set_manager_report_result({"status": "success", "marker": marker})
        barrier.wait(timeout=5)
        return vn.pop_manager_report_result()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, ("A", "B")))

    assert [result["marker"] for result in results] == ["A", "B"]
