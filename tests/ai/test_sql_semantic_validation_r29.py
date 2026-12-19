"""Structural SQL verification regressions for cached, model, and template paths."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from business_analyzer.ai.base import AIVanna
from business_analyzer.ai.deterministic_sql import deterministic_sql
from business_analyzer.ai.query_semantics import (
    semantic_sql_issues,
    validate_semantic_sql,
)

JANUARY_COMPANY_SQL = (
    "SELECT SUM(TotalSinIva) AS valor FROM banco_datos "
    "WHERE Fecha >= '2025-01-01' AND Fecha < '2025-02-01' "
    "AND DocumentosCodigo NOT IN ('XY','AS','TS','YX','ISC')"
)

CACHED_GROUP_QUESTIONS = (
    "Ventas sin IVA por sucursal en noviembre de 2025",
    "Ventas sin IVA por marca en noviembre de 2025",
    "Ventas sin IVA por vendedor en noviembre de 2025",
    "Ventas sin IVA por día en noviembre de 2025",
    "Ventas sin IVA de los lunes de noviembre de 2025",
)


def _bare_vanna() -> AIVanna:
    vn = object.__new__(AIVanna)
    vn._init_manager_report_context()
    vn.provider = "groq"
    return vn


def _model_decorator(return_value):
    def decorator(_provider):
        def wrap(_fn):
            def call(*_args, **_kwargs):
                return return_value

            return call

        return wrap

    return decorator


@pytest.mark.parametrize("question", CACHED_GROUP_QUESTIONS)
def test_wrong_cached_grouped_or_weekday_sql_is_rejected(question):
    assert validate_semantic_sql(question, JANUARY_COMPANY_SQL) is False
    issues = semantic_sql_issues_from_question(question)
    assert issues


def semantic_sql_issues_from_question(question):
    from business_analyzer.ai.query_semantics import parse_business_query

    return semantic_sql_issues(parse_business_query(question), JANUARY_COMPANY_SQL)


def test_wrong_period_is_rejected_for_november_sales():
    question = "Ventas sin IVA en noviembre de 2025"
    valid = deterministic_sql(question)
    assert valid
    assert validate_semantic_sql(question, valid) is True
    wrong = valid.replace("2025-11-01", "2025-01-01").replace(
        "2025-12-01", "2025-02-01"
    )
    assert validate_semantic_sql(question, wrong) is False
    assert any(
        issue.startswith("period_windows_mismatch")
        for issue in validate_issues(question, wrong)
    )


def test_branch_exclusion_operator_is_not_accepted_as_branch_filter():
    question = "Ventas sin IVA de FEF en noviembre de 2025"
    valid = deterministic_sql(question)
    assert valid
    assert validate_semantic_sql(question, valid) is True
    wrong = valid.replace("DocumentosCodigo = 'FEF'", "DocumentosCodigo <> 'FEF'")
    assert validate_semantic_sql(question, wrong) is False
    issues = validate_issues(question, wrong)
    assert any("branch" in issue for issue in issues)


def test_monthly_grouping_requires_month_expression_not_arbitrary_group_by():
    question = "Ventas sin IVA cada mes de 2025"
    valid = deterministic_sql(question)
    assert valid
    assert validate_semantic_sql(question, valid) is True
    wrong = valid.replace("GROUP BY MONTH(Fecha)", "GROUP BY marca")
    assert validate_semantic_sql(question, wrong) is False
    issues = validate_issues(question, wrong)
    assert any("grouping" in issue for issue in issues)


def test_ticket_denominator_must_be_document_identity_not_customers():
    question = "Ticket promedio sin IVA en noviembre de 2025"
    valid = deterministic_sql(question)
    assert valid
    assert validate_semantic_sql(question, valid) is True
    wrong = (
        "SELECT SUM(TotalSinIva) / NULLIF(COUNT(DISTINCT TercerosID), 0) "
        "AS valor FROM banco_datos WHERE Fecha >= '2025-11-01' "
        "AND Fecha < '2025-12-01'"
    )
    assert validate_semantic_sql(question, wrong) is False
    issues = validate_issues(question, wrong)
    assert any("metric" in issue or "ticket" in issue for issue in issues)


def test_correct_grouped_branch_sql_is_accepted():
    question = "Ventas sin IVA por sucursal en noviembre de 2025"
    sql = (
        "SELECT DocumentosCodigo AS clave, SUM(TotalSinIva) AS valor "
        "FROM banco_datos WHERE ((Fecha >= '2025-11-01' AND Fecha < '2025-12-01')) "
        "AND DocumentosCodigo NOT IN ('XY','AS','TS','YX','ISC') "
        "GROUP BY DocumentosCodigo"
    )
    assert validate_semantic_sql(question, sql) is True


def test_parse_failure_and_stacked_statements_fail_closed():
    question = "Ventas sin IVA en noviembre de 2025"
    assert validate_semantic_sql(question, "NOT SQL") is False
    assert validate_semantic_sql(question, "SELECT 1; DROP TABLE banco_datos") is False


def validate_issues(question, sql):
    from business_analyzer.ai.query_semantics import parse_business_query

    return semantic_sql_issues(parse_business_query(question), sql)


@pytest.mark.parametrize("question", CACHED_GROUP_QUESTIONS)
def test_generate_sql_discards_incorrect_cached_sql(question, monkeypatch):
    vn = _bare_vanna()
    cache = MagicMock()
    cache.get.return_value = JANUARY_COMPANY_SQL
    vn._query_cache = cache
    monkeypatch.setattr(
        "business_analyzer.ai.sql_runtime.with_circuit_breaker",
        lambda _provider: _model_decorator(None)(None),
    )
    assert AIVanna.generate_sql(vn, question) is None
    cache.delete.assert_called_once_with(question)


def test_generate_sql_rejects_wrong_model_generated_sql(monkeypatch):
    vn = _bare_vanna()
    vn._query_cache = MagicMock()
    vn._query_cache.get.return_value = None
    monkeypatch.setattr(
        "business_analyzer.ai.sql_runtime.with_circuit_breaker",
        lambda _provider: _model_decorator(JANUARY_COMPANY_SQL)(None),
    )
    question = "Ventas sin IVA por sucursal en noviembre de 2025"
    assert AIVanna.generate_sql(vn, question) is None


def test_generate_sql_rejects_invalid_legacy_template_sql():
    vn = _bare_vanna()
    vn._query_cache = MagicMock()
    vn._query_cache.get.return_value = None
    with patch.object(AIVanna, "_top_customers_sql_template", return_value="SELECT 1"):
        assert AIVanna.generate_sql(vn, "Top 10 clientes con mayor facturación") is None


def test_ask_nl_marks_results_at_row_limit_as_truncated(monkeypatch):
    import pandas as pd

    from business_analyzer.ai import bi_api

    class _Engine:
        def generate_sql(self, **_kwargs):
            return (
                "SELECT DocumentosCodigo AS clave FROM banco_datos "
                "WHERE Fecha >= '2026-11-01' AND Fecha < '2026-12-01'"
            )

    seen: list[str] = []

    def fake_run(_engine, sql):
        seen.append(sql)
        return pd.DataFrame([{"clave": str(i)} for i in range(6)])

    monkeypatch.setattr(bi_api, "_run_ask_sql", fake_run)
    result = bi_api.ask_nl(
        "Ventas sin IVA en noviembre de 2026", vn=_Engine(), row_limit=5
    )
    assert "TOP 6" in seen[0]
    assert result["ok"] is True
    assert result["row_count"] == 5
    assert len(result["rows"]) == 5
    assert result["row_limit"] == 5
    assert result["truncated"] is True
    assert result["total_row_count"] is None


def test_generate_sql_rejects_semantically_wrong_legacy_template_sql():
    vn = _bare_vanna()
    vn._query_cache = MagicMock()
    vn._query_cache.get.return_value = None
    wrong_template = (
        "SELECT TOP 10 marca AS Cliente, SUM(TotalSinIva) AS Ventas "
        "FROM banco_datos GROUP BY marca ORDER BY Ventas DESC"
    )
    with patch.object(
        AIVanna, "_top_customers_sql_template", return_value=wrong_template
    ):
        assert AIVanna.generate_sql(vn, "Top 10 clientes con mayor facturación") is None
