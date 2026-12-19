"""A broken generator, a renamed question, or a missing catalog cannot pass."""

import inspect
from decimal import Decimal

from business_analyzer.ai import bi_api
from business_analyzer.ai.capability import classify_business_capability
from business_analyzer.bi_acceptance.catalog import questions
from business_analyzer.bi_acceptance.compare import judge
from business_analyzer.bi_acceptance.runner import offline_report, run_question


def test_unavailable_generator_cannot_pass_a_numerical_question():
    item = next(row for row in questions() if row["id"] == "ventas-001")

    def broken(_question: str) -> dict:
        return {"ok": False, "failure_kind": "ai"}

    result = run_question(
        item,
        ask=broken,
        query=lambda _sql: [{"valor": Decimal("10")}],
        surface="engine",
    )
    assert result["passed"] is False
    assert result["outcome"] == "failed"


def test_wording_changes_do_not_change_capability():
    dated = classify_business_capability(
        "Total de ventas sin IVA, noviembre 2026, por favor"
    )
    catalog = classify_business_capability(
        "¿Cuánto fue el total de ventas sin IVA en noviembre de 2026?"
    )
    assert dated is None
    assert catalog is None
    assert classify_business_capability("¿Cuánto vendimos?") == "ambiguous"


def test_production_does_not_import_the_benchmark_catalog():
    source = inspect.getsource(bi_api)
    assert "bi_acceptance" not in source
    report = offline_report()
    assert report["live_accuracy"] is None


def test_incorrect_and_missing_results_are_not_successes():
    wrong = judge(
        "decimal_sum",
        [{"valor": Decimal("10.00")}],
        {"ok": True, "rows": [{"valor": "99.00"}]},
    )
    assert wrong["passed"] is False
    missing = judge(
        "unsupported",
        None,
        {"ok": False, "failure_kind": "missing"},
        expect_failure="unsupported",
    )
    assert missing["passed"] is False
    absent = judge("decimal_sum", [{"valor": Decimal("1")}], None)
    assert absent["passed"] is False
    assert absent["difference_class"] == "not_run"


def test_grouped_ranking_sets_and_empty_results_compare_exactly():
    grouped = judge(
        "grouped",
        [{"clave": "FED", "valor": Decimal("1.00")}],
        {"ok": True, "rows": [{"clave": "FED", "valor": "1.00"}]},
    )
    ranking = judge(
        "ranking",
        [{"clave": "A", "valor": Decimal("2")}],
        {"ok": True, "rows": [{"clave": "A", "valor": "9"}]},
    )
    members = judge(
        "member_set",
        [{"clave": "FED"}, {"clave": "FET"}],
        {"ok": True, "rows": [{"clave": "FET"}, {"clave": "FED"}]},
    )
    empty = judge("empty", [], {"ok": True, "rows": []})
    zero = judge(
        "zero",
        [{"valor": Decimal("0")}],
        {"ok": True, "rows": [{"valor": "0"}]},
    )
    points = judge(
        "percentage",
        [{"numerador": Decimal("1"), "denominador": Decimal("2")}],
        {"ok": True, "rows": [{"valor": "50"}]},
    )
    assert grouped["passed"] is True
    assert ranking["passed"] is False
    assert members["passed"] is True
    assert empty["passed"] is True
    assert zero["passed"] is True
    assert points["passed"] is False
    assert points["difference_class"] == "percent_points"


def test_internal_probe_cannot_inflate_live_accuracy():
    item = next(row for row in questions() if row["id"] == "excl-xy")
    result = run_question(item, surface="engine")
    assert result["passed"] is False
    assert result["outcome"] == "unexecuted"
    summary_outcomes = {"supported", "unsupported", "ambiguous", "failed", "unexecuted"}
    assert result["outcome"] in summary_outcomes
