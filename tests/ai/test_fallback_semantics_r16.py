"""A provider timeout must not answer a different business question."""

from datetime import date

import pytest

from business_analyzer.ai.bi_api import ask_nl
from tests.ai.test_filtered_comparison_r15 import _database, _row

TODAY = date(2026, 12, 17)


class _Engine:
    def __init__(self, database):
        self.db = database
        self.calls = 0

    def generate_sql(self, **_kwargs):
        self.calls += 1
        raise TimeoutError("primary unavailable")


def _freeze(monkeypatch, today=TODAY):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: today,
    )


def _ask(monkeypatch, question, rows, today=TODAY):
    _freeze(monkeypatch, today)
    database = _database(rows)
    engine = _Engine(database)
    result = ask_nl(question, vn=engine)
    return engine, database, result


def _value(result):
    return result["rows"][0]["valor"]


def test_sin_calle_5_excludes_that_branch(monkeypatch):
    rows = [
        _row("2026-11-15", "FET", 10),
        _row("2026-11-15", "FED", 90),
        _row("2026-11-15", "FED", 1000, code="XY"),
    ]
    _engine, database, result = _ask(
        monkeypatch,
        "Ventas sin IVA sin Calle 5 en noviembre 2026",
        rows,
    )
    assert result["ok"] is True
    assert "DocumentosCodigo <> 'FET'" in result["sql"]
    assert _value(result) == 90
    assert len(database.sql) == 1


def test_negative_branches_keep_the_other_sales(monkeypatch):
    rows = [
        _row("2026-11-15", "FEF", 7),
        _row("2026-11-15", "FED", 90),
        _row("2026-11-15", "FET", 10),
    ]
    _engine, _database_handle, center = _ask(
        monkeypatch,
        "Ventas sin IVA sin Sika Center en noviembre 2026",
        rows,
    )
    assert center["ok"] is True
    assert _value(center) == 100
    _engine, _database_handle, principal = _ask(
        monkeypatch,
        "Ventas sin IVA sin almacén principal en noviembre 2026",
        rows,
    )
    assert principal["ok"] is True
    assert _value(principal) == 17


def test_sin_devoluciones_is_not_the_returns_total(monkeypatch):
    rows = [
        (
            "2026-11-15",
            "FET",
            "1",
            10,
            10,
            0,
            2,
            "OTHER",
            "ACME",
            "SKU1",
            "GEN",
            "1",
            "T1",
        ),
        (
            "2026-11-15",
            "FET",
            "2",
            -4,
            -4,
            0,
            -1,
            "OTHER",
            "ACME",
            "SKU1",
            "GEN",
            "1",
            "T1",
        ),
    ]
    _engine, database, result = _ask(
        monkeypatch,
        "Ventas sin IVA en noviembre 2026 sin devoluciones",
        rows,
    )
    assert result["ok"] is True
    assert "Cantidad >= 0" in result["sql"]
    assert "Cantidad < 0" not in result["sql"]
    assert _value(result) == 10
    assert len(database.sql) == 1


def test_negative_brand_filter_drops_that_brand(monkeypatch):
    rows = [
        _row("2026-11-15", "FET", 5, marca="SIKA"),
        _row("2026-11-15", "FET", 8, marca="OTHER"),
    ]
    _engine, _database_handle, result = _ask(
        monkeypatch,
        "Ventas sin IVA sin marca SIKA en noviembre 2026",
        rows,
    )
    assert result["ok"] is True
    assert "UPPER(LTRIM(RTRIM(marca))) <> 'SIKA'" in result["sql"]
    assert _value(result) == 8


@pytest.mark.parametrize(
    "question",
    [
        "Ventas sin IVA en noviembre 2026 sin descuentos",
        "Ventas sin IVA en noviembre 2026 excepto Calle 5",
        "Ventas sin IVA en noviembre 2026 excluyendo una marca",
        "Ventas sin IVA de noviembre 2026 por factura",
        "Ventas sin IVA de noviembre 2026 por cliente",
        "Ventas sin IVA de noviembre 2026 por producto",
        "Ventas sin IVA de noviembre 2026 por vendedor",
        "Ventas sin IVA de noviembre 2026 por categoría",
        "Ventas sin IVA de noviembre 2026 por sede",
        "Ventas sin IVA de enero 2028",
        "Ventas sin IVA de Calle 5 y del almacén principal en noviembre 2026",
        "Ventas sin IVA 15 en noviembre 2026",
    ],
)
def test_unsupported_questions_execute_no_sql(monkeypatch, question):
    engine, database, result = _ask(monkeypatch, question, [])
    assert engine.calls in {0, 1}
    if engine.calls == 0:
        assert result["failure_kind"] in {"unsupported", "ambiguous"}
    assert result["ok"] is False
    assert database.sql == []
    assert result.get("sql") in {None, ""}


def test_the_current_month_is_not_a_closed_month(monkeypatch):
    engine, database, result = _ask(
        monkeypatch,
        "Ventas sin IVA en noviembre 2026",
        [_row("2026-11-15", "FET", 10)],
        today=date(2026, 11, 15),
    )
    assert result["ok"] is False
    assert database.sql == []
    assert engine.calls == 1


def test_a_closed_month_still_answers(monkeypatch):
    _engine, database, result = _ask(
        monkeypatch,
        "Ventas sin IVA en noviembre 2026",
        [_row("2026-11-15", "FET", 10)],
        today=date(2026, 12, 17),
    )
    assert result["ok"] is True
    assert _value(result) == 10
    assert len(database.sql) == 1
