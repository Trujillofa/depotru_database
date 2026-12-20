"""Acceptance scoring separates answer accuracy from refusal accuracy."""

import json

from business_analyzer.bi_acceptance.catalog import questions
from business_analyzer.bi_acceptance.cli import main
from business_analyzer.bi_acceptance.compare import judge
from business_analyzer.bi_acceptance.runner import run_set, summarize


def _result(qid, comparison, outcome, passed):
    return {
        "id": qid,
        "surface": "engine",
        "comparison": comparison,
        "outcome": outcome,
        "passed": passed,
    }


def test_failed_refusal_is_not_counted_as_wrong_numerical_answer():
    summary = summarize(
        [
            _result("a", "decimal_sum", "supported", True),
            _result("r", "unavailable", "failed", False),
        ],
        surface="engine",
    )
    assert summary["expected_answers"] == 1
    assert summary["expected_refusals"] == 1
    assert summary["answer_accuracy"] == 1.0
    assert summary["refusal_accuracy"] == 0.0
    assert summary["overall_accuracy"] == 0.5
    assert summary["supported_numerical_accuracy"] == 1.0
    assert summary["business_accuracy"] == 0.5
    assert summary["accuracy_denominator"] == 1
    assert summary["failed_answers"] == 0
    assert summary["failed_refusals"] == 1


def test_catalog_refusals_are_excluded_from_answer_denominator():
    items = questions()
    results = []
    for item in items:
        if item["comparison"] in {"unsupported", "ambiguous", "unavailable"}:
            results.append(
                _result(
                    item["id"],
                    item["comparison"],
                    item["comparison"],
                    True,
                )
            )
        else:
            results.append(_result(item["id"], item["comparison"], "supported", True))
    summary = summarize(results, surface="engine")
    assert summary["total"] == 677
    assert summary["expected_answers"] == 561
    assert summary["expected_refusals"] == 116
    assert summary["answer_accuracy"] == 1.0
    assert summary["refusal_accuracy"] == 1.0
    assert summary["overall_accuracy"] == 1.0
    assert summary["accuracy_denominator"] == 561


def test_null_scalar_and_blank_ranking_key_match_the_same_reference():
    null_scalar = judge(
        "decimal_sum",
        [{"valor": None}],
        {"ok": True, "rows": [{"valor": None}]},
    )
    missing_scalar = judge(
        "decimal_sum",
        [{"valor": None}],
        {"ok": True, "rows": []},
    )
    blank_ranking = judge(
        "ranking",
        [{"clave": "", "valor": 2}, {"clave": "B", "valor": 1}],
        {
            "ok": True,
            "rows": [{"clave": "", "valor": "2"}, {"clave": "B", "valor": "1"}],
        },
    )
    zero_from_null = judge(
        "zero",
        [{"valor": None}],
        {"ok": True, "rows": [{"valor": "0"}]},
    )
    zero_both_null = judge(
        "zero",
        [{"valor": None}],
        {"ok": True, "rows": [{"valor": None}]},
    )
    zero_sum = judge(
        "decimal_sum",
        [{"valor": None}],
        {"ok": True, "rows": [{"valor": "0"}]},
    )
    assert null_scalar["passed"] is True
    assert missing_scalar["passed"] is False
    assert blank_ranking["passed"] is True
    assert zero_from_null["passed"] is True
    assert zero_both_null["passed"] is True
    assert zero_sum["passed"] is True


def test_unexecuted_items_remain_in_expected_denominators():
    summary = summarize(
        [
            _result("a", "decimal_sum", "unexecuted", False),
            _result("r", "unavailable", "unexecuted", False),
        ],
        surface="engine",
    )
    assert summary["expected_answers"] == 1
    assert summary["expected_refusals"] == 1
    assert summary["answer_accuracy"] == 0.0
    assert summary["refusal_accuracy"] == 0.0
    assert summary["overall_accuracy"] == 0.0


def test_quota_pause_stops_remaining_questions_and_keeps_pending_unrecorded():
    calls = []

    def ask(_question):
        calls.append("ask")
        return {"ok": False, "failure_kind": "ai", "provider_failure": "quota"}

    items = [
        {
            "id": "r1",
            "category": "refusal",
            "comparison": "unsupported",
            "question": "q1",
            "expect_failure": "unsupported",
        },
        {
            "id": "r2",
            "category": "refusal",
            "comparison": "unsupported",
            "question": "q2",
            "expect_failure": "unsupported",
        },
    ]
    summary = run_set(items, ask=ask, surface="engine")
    assert calls == ["ask"]
    assert summary["paused"] is True
    assert summary["pause_reason"] == "provider_quota"
    assert len(summary["results"]) == 1


def test_resume_after_quota_preserves_evidence_and_finishes_pending(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("BI_ACCEPTANCE_CACHE", str(tmp_path))
    items = [
        {
            "id": "r1",
            "category": "refusal",
            "comparison": "unsupported",
            "question": "q1",
            "expect_failure": "unsupported",
            "execute_reference": False,
        },
        {
            "id": "r2",
            "category": "refusal",
            "comparison": "unsupported",
            "question": "q2",
            "expect_failure": "unsupported",
            "execute_reference": False,
        },
    ]
    calls = []
    mode = {"quota": True}

    def select_questions(**_kwargs):
        return items

    def ask(question):
        calls.append(question)
        if mode["quota"]:
            return {"ok": False, "failure_kind": "ai", "provider_failure": "quota"}
        return {"ok": False, "failure_kind": "unsupported"}

    monkeypatch.setattr(
        "business_analyzer.bi_acceptance.runner.select_questions", select_questions
    )
    monkeypatch.setattr(
        "business_analyzer.bi_acceptance.surfaces.ask_for", lambda _surface: ask
    )
    assert main(["live", "--confirm-live", "--surface", "engine"]) == 1
    runs = sorted((tmp_path / "runs").iterdir())
    assert len(runs) == 1
    first_manifest = json.loads((runs[0] / "manifest.json").read_text())
    assert first_manifest["paused"] is True
    assert first_manifest["summaries"][0]["executed_now"] == 1
    assert (runs[0] / "engine-summary.json").exists()
    assert (runs[0] / "engine-checkpoint.json").exists()
    assert calls == ["q1"]

    mode["quota"] = False
    calls.clear()
    assert main(["resume", "--confirm-live", "--surface", "engine"]) == 0
    runs_after = sorted((tmp_path / "runs").iterdir())
    assert len(runs_after) == 2
    assert (runs[0] / "manifest.json").exists()
    assert calls == ["q1", "q2"]
    latest = json.loads((tmp_path / "engine-latest.json").read_text())
    assert latest["supported"] == 0
    assert latest["unsupported"] == 2
    assert latest["failed"] == 0
