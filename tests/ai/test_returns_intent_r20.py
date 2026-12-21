"""Sales that mention returns must not become a returns-only total."""

from datetime import date

import pytest

from business_analyzer.ai.bi_api import ask_nl
from tests.ai.test_invoice_counts_r19 import CODEX_FIXTURE, _database, _Engine

TODAY = date(2026, 12, 17)


def _freeze(monkeypatch):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: TODAY,
    )


def _ask(monkeypatch, question, rows=CODEX_FIXTURE):
    _freeze(monkeypatch)
    database = _database(rows)
    result = ask_nl(question, vn=_Engine(database))
    return database, result


def _value(result):
    return result["rows"][0]["valor"]


@pytest.mark.parametrize(
    ("question", "expected", "returns_only", "exclude_returns"),
    [
        ("Ventas sin IVA de noviembre 2026", 95, False, False),
        ("Ventas sin IVA de noviembre 2026 con devoluciones", 95, False, False),
        ("Ventas sin IVA de noviembre 2026 sin devoluciones", 100, False, True),
        ("Devoluciones sin IVA de noviembre 2026", -5, True, False),
        ("Ventas netas sin IVA de noviembre 2026", 95, False, False),
    ],
)
def test_mixed_document_sales_and_returns_keep_their_metrics(
    monkeypatch, question, expected, returns_only, exclude_returns
):
    database, result = _ask(monkeypatch, question)
    assert result["ok"] is True
    assert _value(result) == expected
    sql = result["sql"].lower()
    assert "totalsiniva" in sql
    if returns_only:
        assert "cantidad < 0" in sql
        assert "cantidad >= 0" not in sql
        assert "sum(totalsiniva)" not in sql.replace(" ", "")
    elif exclude_returns:
        assert "cantidad >= 0" in sql
        assert "cantidad < 0" not in sql
        assert "sum(totalsiniva)" in sql.replace(" ", "")
    else:
        assert "cantidad < 0" not in sql
        assert "cantidad >= 0" not in sql
        assert "sum(totalsiniva)" in sql.replace(" ", "")
    assert len(database.sql) == 1
    for code in ("XY", "AS", "TS", "YX", "ISC"):
        assert code in result["sql"]


def test_including_returns_stays_signed_sales(monkeypatch):
    database, result = _ask(
        monkeypatch,
        "Ventas sin IVA de noviembre 2026 incluyendo las devoluciones",
    )
    assert result["ok"] is True
    assert _value(result) == 95
    assert "Cantidad < 0" not in result["sql"]
    assert len(database.sql) == 1


def test_returns_of_sales_stay_the_returns_total(monkeypatch):
    _database_handle, valued = _ask(
        monkeypatch,
        "Cuál es el valor sin IVA de las devoluciones en noviembre de 2026",
    )
    assert valued["ok"] is True
    assert _value(valued) == -5
    assert "Cantidad < 0" in valued["sql"]
    _database_handle, named = _ask(
        monkeypatch,
        "Ventas sin IVA de las devoluciones en noviembre 2026",
    )
    assert named["ok"] is True
    assert _value(named) == -5
    assert "Cantidad < 0" in named["sql"]


def test_branch_sales_with_returns_are_not_the_company_returns(monkeypatch):
    database, result = _ask(
        monkeypatch,
        "Ventas sin IVA de Calle 5 con devoluciones en noviembre 2026",
    )
    assert result["ok"] is True
    assert "DocumentosCodigo = 'FET'" in result["sql"]
    assert "Cantidad < 0" not in result["sql"]
    assert _value(result) == 10
    assert len(database.sql) == 1


@pytest.mark.parametrize(
    "question",
    [
        "Ventas y devoluciones sin IVA en noviembre 2026",
        "Ventas o devoluciones sin IVA en noviembre 2026",
        "Ventas sin IVA solo devoluciones en noviembre 2026",
        "Ventas sin IVA solo de devoluciones en noviembre 2026",
        "Total sin IVA con devoluciones en noviembre 2026",
        "Ventas sin IVA devoluciones en noviembre 2026",
    ],
)
def test_competing_sales_and_returns_refuse_before_sql(monkeypatch, question):
    database, result = _ask(monkeypatch, question)
    assert result["ok"] is False
    assert database.sql == []
    assert result.get("sql") in {None, ""}
    assert isinstance(result.get("error"), str) and result["error"].strip()


def test_yes_no_inclusion_question_stays_definitional(monkeypatch):
    database, result = _ask(
        monkeypatch,
        "¿El total de ventas sin IVA de noviembre de 2026 incluye las devoluciones?",
    )
    assert result["ok"] is True
    assert result.get("type") == "text"
    assert "incluye" in result["text"].lower() or "neto" in result["text"].lower()
    assert database.sql == []
