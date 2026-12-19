"""Codex counterexamples for comparison, resume, and deadlines."""

import time

from business_analyzer.bi_acceptance.cli import main
from business_analyzer.bi_acceptance.compare import judge
from business_analyzer.bi_acceptance.runner import run_question, run_set
from business_analyzer.bi_acceptance.surfaces import _limit


def test_duplicate_group_keys_cannot_pass():
    judgment = judge(
        "grouped",
        [{"clave": "A", "valor": 1}],
        {"rows": [{"clave": "A", "valor": 99}, {"clave": "A", "valor": 1}]},
    )
    assert judgment["passed"] is False
    assert judgment["difference_class"] == "duplicate"


def test_colombian_currency_parses_with_explicit_rules():
    reference = [{"valor": "1234567.89"}]
    for text in ("$1.234.567,89", "$ 1234567,89", "1234567.89", "1.234.567,89"):
        judgment = judge("decimal_sum", reference, {"rows": [{"valor": text}]})
        assert judgment["passed"] is True, text
    thousands = judge(
        "decimal_sum",
        [{"valor": 123456}],
        {"rows": [{"valor": "$ 123.456"}]},
    )
    assert thousands["passed"] is True
    ambiguous = judge("decimal_sum", [{"valor": 1.234}], {"rows": [{"valor": "1.234"}]})
    assert ambiguous["passed"] is False
    negative = judge("decimal_sum", [{"valor": -10}], {"rows": [{"valor": "($ 10)"}]})
    assert negative["passed"] is True
    signed = judge("decimal_sum", [{"valor": -10}], {"rows": [{"valor": "-10.00"}]})
    assert signed["passed"] is True


def test_missing_duplicate_and_malformed_rows_fail():
    reference = [{"clave": "A", "valor": 1}]
    missing = judge("grouped", reference, {"rows": [{"clave": "B", "valor": 1}]})
    extra = judge(
        "grouped",
        reference,
        {"rows": [{"clave": "A", "valor": 1}, {"clave": "B", "valor": 2}]},
    )
    malformed = judge("grouped", reference, {"rows": [{"clave": "A"}]})
    null_value = judge("grouped", reference, {"rows": [{"clave": "A", "valor": None}]})
    assert missing["passed"] is False
    assert extra["passed"] is False
    assert malformed["passed"] is False
    assert null_value["passed"] is False


def test_ranking_order_and_membership_cardinality():
    ranking = judge(
        "ranking",
        [{"clave": "A", "valor": 2}, {"clave": "B", "valor": 1}],
        {"rows": [{"clave": "B", "valor": 1}, {"clave": "A", "valor": 2}]},
    )
    assert ranking["passed"] is False
    members = judge(
        "member_set",
        [{"clave": "abc"}],
        {"rows": [{"clave": "abc"}, {"clave": "abc"}]},
    )
    assert members["passed"] is False
    named = judge(
        "member_set",
        [{"clave": "abc"}],
        {"rows": [{"clave": "abc", "nombre": "cliente"}]},
    )
    assert named["passed"] is False


def test_blocking_work_does_not_wait_out_a_short_deadline():
    started = time.monotonic()
    result = _limit(lambda: time.sleep(0.3) or {"ok": True}, 0.01)
    elapsed = time.monotonic() - started
    assert result["failure_kind"] == "timeout"
    assert elapsed < 0.2


def test_reference_sql_failure_does_not_stop_the_next_question():
    calls = []

    def query(_sql):
        calls.append("query")
        raise RuntimeError("reference exploded")

    def ask(question):
        calls.append(question)
        return {"ok": True, "rows": [{"valor": 1}]}

    item = {
        "id": "q1",
        "category": "sales_history",
        "comparison": "decimal_sum",
        "question": "uno",
        "execute_reference": True,
        "reference_sql": "SELECT 1 AS valor",
    }
    nxt = dict(item, id="q2", question="dos", execute_reference=False)
    summary = run_set([item, nxt], query=query, ask=ask, surface="engine")
    assert [row["id"] for row in summary["results"]] == ["q1", "q2"]
    assert summary["results"][0]["difference_class"] == "reference_failure"
    assert summary["results"][1]["difference_class"] != "reference_failure"


def test_vanna_http_prefers_raw_dataframe_rows(monkeypatch):
    from business_analyzer.bi_acceptance import surfaces

    monkeypatch.setenv("BI_BENCH_VANNA_URL", "http://vanna")
    responses = [
        {"type": "sql", "id": "q1", "text": "SELECT 1 AS valor"},
        {
            "type": "df",
            "id": "q1",
            "df": '[{"valor":"$1"}]',
            "df_raw": '[{"valor":1.5}]',
        },
    ]
    monkeypatch.setattr(
        surfaces, "_json_request", lambda *_args, **_kwargs: responses.pop(0)
    )
    result = surfaces.vanna_http_ask("total")
    assert result["ok"] is True
    assert result["rows"] == [{"valor": 1.5}]


def test_unconfigured_surface_does_not_run_reference_sql():
    def query(_sql):
        raise AssertionError("reference sql ran")

    item = {
        "id": "q1",
        "category": "sales_history",
        "comparison": "decimal_sum",
        "question": "uno",
        "execute_reference": True,
        "reference_sql": "SELECT 1 AS valor",
    }
    result = run_question(
        item,
        query=query,
        ask=lambda _question: {"ok": False, "failure_kind": "unexecuted"},
        surface="vanna_http",
    )
    assert result["difference_class"] == "not_run"


def test_empty_selection_is_not_success():
    assert main(["single", "does-not-exist", "--confirm-live"]) == 2


def test_successful_resume_reuses_without_a_new_call(monkeypatch, tmp_path):
    monkeypatch.setenv("BI_ACCEPTANCE_CACHE", str(tmp_path))
    calls = []
    item = {
        "id": "only",
        "category": "refusal",
        "comparison": "unavailable",
        "question": "metrica no definida",
        "execute_reference": False,
        "expect_failure": "missing",
    }

    def select_questions(**_kwargs):
        return [item]

    def ask(_question):
        calls.append("ask")
        return {"ok": False, "failure_kind": "missing"}

    monkeypatch.setattr(
        "business_analyzer.bi_acceptance.runner.select_questions", select_questions
    )
    monkeypatch.setattr(
        "business_analyzer.bi_acceptance.surfaces.ask_for", lambda _surface: ask
    )
    monkeypatch.setattr("business_analyzer.bi_acceptance.cli._query", lambda _sql: [])
    assert main(["live", "--confirm-live", "--surface", "engine"]) == 0
    assert calls == ["ask"]
    calls.clear()
    assert main(["resume", "--confirm-live", "--surface", "engine"]) == 0
    assert calls == []
