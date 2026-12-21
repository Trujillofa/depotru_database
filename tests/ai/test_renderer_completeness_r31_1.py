"""R31.1: every populated QueryPlan field must be consumed or refused."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from business_analyzer.ai.deterministic_sql import (
    PeriodWindow,
    PlanFilter,
    QueryPlan,
    build_query_plan,
    render_plan,
    render_plan_detailed,
    route_deterministic,
)

TODAY = date(2026, 12, 17)


@pytest.fixture(autouse=True)
def _freeze(monkeypatch):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: TODAY,
    )


def _base(question: str) -> QueryPlan:
    plan = build_query_plan(question)
    assert plan is not None, question
    return plan


def test_rendered_query_records_consumed_features():
    plan = _base("Ventas sin IVA de la marca SIKA en noviembre de 2025")
    rendered = render_plan_detailed(plan)
    assert rendered is not None
    assert rendered.consumed_features >= {
        "metric:sales",
        "tax:sin_iva",
        "period:0",
        "filter:0:brand",
    }
    assert rendered.result_schema == ("valor",)


def test_scalar_cannot_silently_ignore_grouping_rank_or_special_or_override():
    base = _base("Ventas sin IVA en noviembre de 2025")
    assert render_plan(base) is not None

    for changed in (
        replace(base, rank_n=5),
        replace(base, daily_average=True),
        replace(base, monthly=True),
        replace(base, special="negative_profit_products"),
        replace(base, branch_comparison=("FED", "FET")),
        replace(base, minimum_documents=2),
        replace(base, filters=(PlanFilter("unknown_kind", "x"),)),
        replace(base, comparison="period"),
    ):
        assert render_plan(changed) is None, changed

    grouped = replace(base, grouping="brand")
    grouped_sql = render_plan(grouped)
    assert grouped_sql is not None
    assert "GROUP BY marca" in grouped_sql


def test_unknown_filter_kind_refuses_instead_of_being_dropped():
    plan = replace(
        _base("Ventas sin IVA en noviembre de 2025"),
        filters=(PlanFilter("brand", "SIKA"), PlanFilter("mystery", "X")),
    )
    assert render_plan(plan) is None


def test_contradictory_branch_comparison_filter_refuses():
    plan = replace(
        _base("Compara ventas sin IVA entre FED y FET en noviembre de 2025"),
        filters=(PlanFilter("branch", "FED"),),
    )
    assert render_plan(plan) is None


def test_ranking_requires_supported_dimension_and_direction():
    base = _base("Top 5 marcas por ventas sin IVA en noviembre de 2025")
    assert render_plan(base) is not None
    assert render_plan(replace(base, grouping="day")) is None
    assert render_plan(replace(base, rank_direction="SIDEWAYS")) is None
    assert render_plan(replace(base, rank_n=0)) is None


def test_document_type_rejects_filters_comparison_and_other_metrics():
    base = _base("Ventas por tipo de documento sin IVA en noviembre de 2025")
    assert render_plan(base) is not None
    assert render_plan(replace(base, filters=(PlanFilter("brand", "SIKA"),))) is None
    assert render_plan(replace(base, metric="profit")) is None
    assert render_plan(replace(base, comparison="period")) is None


def test_special_renderer_rejects_extra_dimensions():
    base = _base(
        "¿Cuántos productos tuvieron utilidad bruta negativa en noviembre de 2025?"
    )
    assert render_plan(base) is not None
    assert render_plan(replace(base, grouping="brand")) is None
    assert render_plan(replace(base, comparison="period")) is None
    assert render_plan(replace(base, rank_n=5)) is None


def test_j3_override_accepts_only_the_declared_contract():
    base = _base("Ventas del almacén FLO en J3System en noviembre de 2024")
    assert render_plan(base) is not None
    assert render_plan(replace(base, grouping="brand")) is None
    assert render_plan(replace(base, filters=(PlanFilter("brand", "SIKA"),))) is None
    assert render_plan(replace(base, tax_mode="con_iva")) is None


def test_daily_average_requires_monthly_group_and_single_period():
    base = _base("Promedio diario de ventas de cada mes de 2025")
    assert render_plan(base) is not None
    assert render_plan(replace(base, grouping="brand")) is None
    assert render_plan(replace(base, monthly=False)) is None
    extra = PeriodWindow("2025-01-01", "2025-02-01", "01/2025", "month")
    assert render_plan(replace(base, periods=(*base.periods, extra))) is None


def test_grouped_comparison_records_grouping_and_comparison_features():
    plan = _base(
        "Compara ventas sin IVA por marca de noviembre de 2025 contra noviembre de 2024."
    )
    rendered = render_plan_detailed(plan)
    assert rendered is not None
    assert "grouping:brand" in rendered.consumed_features
    assert "comparison:period" in rendered.consumed_features
    assert rendered.grouping_keys == ("brand",)
    assert rendered.result_schema == ("clave", "valor_a", "valor_b")


def test_unrenderable_plan_returns_typed_refusal_before_sql():
    question = "Compara ventas por día de noviembre de 2025 contra noviembre de 2024."
    route = route_deterministic(question)
    assert route.kind == "refusal"
    assert route.sql is None
    assert route.failure_kind in {"ambiguous", "unsupported"}
