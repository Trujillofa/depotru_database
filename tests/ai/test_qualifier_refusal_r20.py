"""Supported grouping qualifiers execute; unknown/conflicting ones refuse."""

from datetime import date

import pytest

from business_analyzer.ai.bi_api import ask_nl

TODAY = date(2026, 12, 17)


class _DB:
    def __init__(self):
        self.sql = []

    def execute_readonly_query(self, sql, timeout=None):
        self.sql.append(sql)
        return [{"valor": 1, "clave": "A"}]


class _Engine:
    def __init__(self):
        self.db = _DB()
        self.calls = 0

    def generate_sql(self, *, question="", **_kwargs):
        self.calls += 1
        from business_analyzer.ai.deterministic_sql import deterministic_sql

        sql = deterministic_sql(question)
        if sql is None:
            from business_analyzer.ai.deterministic_sql import (
                DeterministicRefusal,
                deterministic_refusal,
            )

            refusal = deterministic_refusal(question)
            if refusal:
                raise DeterministicRefusal(*refusal)
        return sql


def _ask(monkeypatch, question):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: TODAY,
    )
    engine = _Engine()
    result = ask_nl(question, vn=engine)
    return engine, result


@pytest.mark.parametrize(
    "question",
    [
        "Ventas sin IVA de cada factura en noviembre 2026",
        "Ventas sin IVA negativas en noviembre 2026",
        "Ventas sin IVA positivas en noviembre 2026",
        "Valores negativos sin IVA en noviembre 2026",
        "Ventas sin IVA de facturas individuales en noviembre 2026",
        "Ventas sin IVA de la marca SIKA o del proveedor ACME en noviembre 2026",
        "Ventas sin IVA de la marca SIKA y de la marca PINTUCO en noviembre 2026",
        "Ventas sin IVA del articulo ABC123 o del articulo XYZ999 en noviembre 2026",
        "Ventas sin IVA solo de facturas en noviembre 2026",
        "Ventas sin IVA de las facturas en noviembre 2026",
        "Ventas sin IVA de cada mes en noviembre 2026",
    ],
)
def test_unimplemented_qualifiers_execute_no_sql(monkeypatch, question):
    engine, result = _ask(monkeypatch, question)
    assert engine.calls == 0
    assert result["ok"] is False
    assert result["failure_kind"] in {"unsupported", "ambiguous"}
    assert engine.db.sql == []
    assert result.get("sql") in {None, ""}
    assert isinstance(result.get("error"), str) and result["error"].strip()


@pytest.mark.parametrize(
    ("question", "fragment"),
    [
        (
            "Ventas sin IVA de cada producto en noviembre 2026",
            "GROUP BY ArticulosCodigo",
        ),
        ("Ventas sin IVA de cada cliente en noviembre 2026", "GROUP BY TercerosID"),
        ("Ventas sin IVA de cada vendedor en noviembre 2026", "vendedor_codigo"),
        ("Ventas sin IVA de cada marca en noviembre 2026", "GROUP BY marca"),
        ("Ventas sin IVA de cada sede en noviembre 2026", "GROUP BY DocumentosCodigo"),
    ],
)
def test_grouped_dimensions_execute_supported_sql(monkeypatch, question, fragment):
    engine, result = _ask(monkeypatch, question)
    assert result["ok"] is True, result
    assert fragment.lower() in result["sql"].lower()
    assert len(engine.db.sql) == 1


def test_supported_company_total_still_answers(monkeypatch):
    engine, result = _ask(monkeypatch, "Ventas sin IVA en noviembre 2026")
    assert result["ok"] is True
    assert "SUM(TotalSinIva)" in result["sql"]
    assert len(engine.db.sql) == 1


def test_supported_branch_and_brand_filters_still_answer(monkeypatch):
    engine, result = _ask(
        monkeypatch,
        "Ventas sin IVA de Calle 5 de la marca SIKA en noviembre 2026",
    )
    assert result["ok"] is True
    assert "DocumentosCodigo = 'FET'" in result["sql"]
    assert "UPPER(LTRIM(RTRIM(marca))) = 'SIKA'" in result["sql"]
    assert len(engine.db.sql) == 1
