"""R31.1: presentation labels match the rendered QueryPlan."""

from __future__ import annotations

from datetime import date

import pytest

from business_analyzer.ai.answer_quality import present_answer
from business_analyzer.ai.deterministic_sql import build_query_plan

TODAY = date(2026, 12, 17)


@pytest.fixture(autouse=True)
def _freeze(monkeypatch):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: TODAY,
    )


def test_grouped_period_comparison_presentation_lists_labels_and_metric():
    question = (
        "Compara las ventas sin IVA por marca de noviembre de 2025 "
        "contra noviembre de 2024."
    )
    plan = build_query_plan(question)
    assert plan is not None
    payload = {
        "ok": True,
        "type": "df",
        "columns": ["clave", "valor_a", "valor_b"],
        "rows": [{"clave": "SIKA", "valor_a": 1, "valor_b": 2}],
    }
    presentation = present_answer(question, payload)["presentation"]
    assert presentation["metric"] == plan.metric
    assert presentation["vat_basis"] == "sin_iva"
    assert presentation["grouping"] == {"key": "brand", "label": "marca"}
    assert presentation["comparison"]["kind"] == "period"
    assert presentation["comparison"]["labels"] == ["11/2025", "11/2024"]
    assert presentation["period"]["periods"][0]["start"] == "2025-11-01"
    assert presentation["period"]["periods"][1]["start"] == "2024-11-01"
    assert presentation["truncated"] is False


def test_grouped_branch_comparison_presentation_lists_branch_order_and_filters():
    question = (
        "Compara la utilidad bruta por categoría entre FET y FED en noviembre de 2025."
    )
    payload = {
        "ok": True,
        "type": "df",
        "columns": ["clave", "valor_a", "valor_b"],
        "rows": [{"clave": "CatA", "valor_a": 1, "valor_b": 2}],
    }
    presentation = present_answer(question, payload)["presentation"]
    assert presentation["vat_basis"] == "no_indicado"
    assert presentation["metric_label"] == "utilidad bruta"
    assert presentation["grouping"]["label"] == "categoría"
    assert presentation["comparison"] == {
        "kind": "branches",
        "labels": ["Calle 5", "Almacén Principal"],
    }
    assert presentation["branch"]["code"] == "FET,FED"


def test_ranking_limit_and_truncation_are_explicit():
    question = "Top 5 marcas por ventas sin IVA en noviembre de 2025"
    payload = {
        "ok": True,
        "type": "df",
        "row_limit": 5,
        "row_count": 5,
        "total_row_count": 12,
        "truncated": True,
        "columns": ["clave", "valor"],
        "rows": [{"clave": f"M{i}", "valor": i} for i in range(5)],
    }
    presentation = present_answer(question, payload)["presentation"]
    assert presentation["row_limit"] == 5
    assert presentation["truncated"] is True
    assert presentation["total_row_count"] == 12
    notes = presentation["limitations"]
    assert any("primeros 5" in note for note in notes)
    assert any("truncada" in note.lower() for note in notes)
    assert presentation["grouping"] == {"key": "brand", "label": "marca"}


def test_applied_filters_are_exposed_with_branch_labels():
    question = (
        "Ventas sin IVA de la marca SIKA de la sucursal FEF "
        "en noviembre de 2025 por producto"
    )
    payload = {
        "ok": True,
        "type": "df",
        "columns": ["clave", "nombre", "valor"],
        "rows": [{"clave": "A1", "nombre": "P1", "valor": 1}],
    }
    presentation = present_answer(question, payload)["presentation"]
    applied = presentation["filters"]["applied"]
    assert any(item["kind"] == "brand" and item["value"] == "SIKA" for item in applied)
    assert any(
        item["kind"] == "branch" and item["value"] == "Sika Center" for item in applied
    )
    assert presentation["grouping"]["key"] == "product"
