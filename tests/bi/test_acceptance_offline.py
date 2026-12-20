"""Offline acceptance benchmark. No database and no model."""

from decimal import Decimal

from business_analyzer.bi_acceptance.catalog import DISTRIBUTION
from business_analyzer.bi_acceptance.compare import judge
from business_analyzer.bi_acceptance.runner import offline_report, run_question


def test_offline_catalog_is_complete():
    report = offline_report()
    assert report["errors"] == []
    assert report["ok"] is True
    assert report["questions"] == 444
    for name, minimum in DISTRIBUTION.items():
        assert report["distribution"][name] >= minimum
    assert report["live_accuracy"] is None
    assert report["business_accuracy"] is None


def test_independent_300_questions_are_disjoint_and_unique():
    from business_analyzer.bi_acceptance.catalog import questions
    from business_analyzer.bi_acceptance.independent_catalog import (
        independent_questions,
    )

    independent = independent_questions()
    permanent = [item for item in questions() if not item["id"].startswith("ind-")]
    assert len(independent) == 300
    assert len(permanent) == 144
    independent_ids = {item["id"] for item in independent}
    independent_text = {
        " ".join(item["question"].lower().split()) for item in independent
    }
    permanent_text = {" ".join(item["question"].lower().split()) for item in permanent}
    assert len(independent_ids) == 300
    assert len(independent_text) == 300
    assert independent_ids.isdisjoint({item["id"] for item in permanent})
    assert independent_text.isdisjoint(permanent_text)
    assert {item["id"] for item in questions()} == independent_ids | {
        item["id"] for item in permanent
    }


def test_decimal_comparison_does_not_pass_a_mismatch():
    item_rows = [{"valor": Decimal("10.00")}]
    good = judge("decimal_sum", item_rows, {"rows": [{"valor": "10.00"}]})
    bad = judge("decimal_sum", item_rows, {"rows": [{"valor": "10.05"}]})
    invented = judge(
        "unavailable",
        None,
        {"ok": False, "failure_kind": "missing"},
        expect_failure="missing",
    )
    assert good["passed"] is True
    assert bad["passed"] is False
    assert invented["passed"] is True
    missing_is_not_a_refusal = judge(
        "unsupported",
        None,
        {"ok": False, "failure_kind": "missing"},
        expect_failure="unsupported",
    )
    assert missing_is_not_a_refusal["passed"] is False
    assert "10.00" not in str(good)


def test_exclusion_without_a_surface_is_not_a_pass():
    from business_analyzer.bi_acceptance.catalog import questions

    item = next(row for row in questions() if row["id"] == "excl-xy")
    result = run_question(item, surface="offline")
    assert result["passed"] is False
    assert result["outcome"] == "unexecuted"
