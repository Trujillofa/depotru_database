"""Spanish answer envelope does not invent figures or leak exceptions."""

from business_analyzer.ai.answer_quality import (
    classify_exception,
    present_answer,
    public_message,
)
from business_analyzer.ai.bi_api import ask_nl


def test_present_formats_cop_from_existing_cell():
    payload = present_answer(
        "Ventas sin IVA en noviembre de 2026 del Almacén Principal",
        {
            "type": "df",
            "ok": True,
            "columns": ["valor"],
            "rows": [{"valor": 1500}],
        },
    )
    text = payload["presentation"]["answer"]
    assert "COP" in text
    assert payload["presentation"]["period"]["start"] == "2026-11-01"
    assert payload["presentation"]["branch"]["code"] == "FED"
    assert payload["presentation"]["vat_basis"] == "sin_iva"


def test_empty_zero_and_exception_are_distinct():
    empty = present_answer("noviembre de 2026", {"type": "df", "ok": True, "rows": []})
    zero = present_answer(
        "noviembre de 2026",
        {"type": "df", "ok": True, "rows": [{"valor": 0}]},
    )
    leaked = present_answer(
        "noviembre de 2026",
        {
            "type": "error",
            "ok": False,
            "error": "Traceback pymssql password=secret",
            "failure_kind": "database",
        },
    )
    assert empty["failure_kind"] == "empty"
    assert zero["failure_kind"] == "zero"
    assert "secret" not in leaked["error"]
    assert leaked["error"] == public_message("database")


def test_classify_timeout_is_not_a_database_string():
    assert classify_exception(TimeoutError("db password")) == "timeout"
    assert "password" not in public_message("timeout")


def test_known_refusal_does_not_call_the_model():
    class Boom:
        def generate_sql(self, question, allow_llm_to_see_data=False):
            raise AssertionError("model called")

        def run_sql(self, sql=None, **kwargs):
            raise AssertionError("sql executed")

    out = ask_nl("¿Cuánto vendimos?", vn=Boom())
    assert out["ok"] is False
    assert out["failure_kind"] == "ambiguous"
    assert "presentation" in out
