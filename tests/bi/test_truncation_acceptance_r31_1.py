"""R31.1: explicit truncated grouped comparisons and production row limits."""

from __future__ import annotations

from business_analyzer.bi_acceptance import surfaces
from business_analyzer.bi_acceptance.catalog import questions
from business_analyzer.bi_acceptance.compare import judge
from business_analyzer.bi_acceptance.runner import run_question
from business_analyzer.core.row_limits import (
    bff_max_row_limit,
    truncation_warning,
    vanna_display_row_limit,
)

REFERENCE = [
    {"clave": "C1", "valor_a": 10, "valor_b": 1},
    {"clave": "C2", "valor_a": 20, "valor_b": 2},
    {"clave": "C3", "valor_a": 30, "valor_b": 3},
    {"clave": "C4", "valor_a": 40, "valor_b": 4},
]


def _engine_payload(*, limit: int = 2) -> dict:
    return {
        "ok": True,
        "type": "df",
        "truncated": True,
        "row_limit": limit,
        "row_count": limit,
        "total_row_count": None,
        "rows": [
            {
                "clave": "C1",
                "nombre": "Cliente Uno",
                "valor_a": 10,
                "valor_b": 1,
            },
            {
                "clave": "C2",
                "nombre": "Cliente Dos",
                "valor_a": 20,
                "valor_b": 2,
            },
        ],
        "presentation": {
            "truncated": True,
            "row_limit": limit,
            "limitations": [
                "La respuesta está truncada y no representa el conjunto completo de filas."
            ],
        },
    }


def _vanna_payload(*, limit: int = 2) -> dict:
    return {
        "ok": True,
        "type": "df",
        "truncated": True,
        "row_limit": limit,
        "row_count": limit,
        "returned_row_count": limit,
        "total_row_count": len(REFERENCE),
        "warning": truncation_warning(limit=limit, total=len(REFERENCE)),
        "rows": [
            {"clave": "C1", "valor_a": 10, "valor_b": 1},
            {"clave": "C2", "valor_a": 20, "valor_b": 2},
        ],
    }


def test_catalog_restores_unrestricted_customer_comparisons_as_truncation():
    items = {item["id"]: item for item in questions()}
    for index in range(13, 17):
        item = items[f"r311-{index:03d}"]
        assert item["comparison"] == "truncated_grouped_pair"
        assert "marca SIKA" not in item["question"]
        assert "por cliente" in item["question"]
        assert item["execute_reference"] is True
        assert "marca" not in item["reference_sql"]
        assert "TercerosID" in item["reference_sql"]

    for index in (61, 62):
        item = items[f"r311-{index:03d}"]
        assert item["comparison"] == "grouped_pair"
        assert "de la marca SIKA" in item["question"]


def test_truncated_grouped_pair_accepts_engine_and_vanna_prefixes():
    for payload in (_engine_payload(), _vanna_payload()):
        judgment = judge("truncated_grouped_pair", REFERENCE, payload)
        assert judgment["passed"] is True, judgment
        assert judgment["difference_class"] == "within_tolerance"


def test_truncated_grouped_pair_rejects_malformed_or_incomplete_answers():
    cases = []
    missing_warning = _engine_payload()
    missing_warning["presentation"]["limitations"] = []
    cases.append(("missing_warning", missing_warning))

    vanna_missing_warning = _vanna_payload()
    vanna_missing_warning["warning"] = None
    cases.append(("missing_warning", vanna_missing_warning))

    not_truncated = _engine_payload()
    not_truncated["truncated"] = False
    cases.append(("not_truncated", not_truncated))

    short_prefix = _engine_payload()
    short_prefix["row_count"] = 1
    short_prefix["rows"] = short_prefix["rows"][:1]
    cases.append(("cardinality", short_prefix))

    wrong_prefix = _vanna_payload()
    wrong_prefix["rows"][1]["valor_a"] = 999
    cases.append(("mismatch", wrong_prefix))

    wrong_order = _vanna_payload()
    wrong_order["rows"] = list(reversed(wrong_order["rows"]))
    cases.append(("order", wrong_order))

    bad_total = _vanna_payload()
    bad_total["total_row_count"] = 2
    cases.append(("malformed", bad_total))

    wrong_vanna_total = _vanna_payload()
    wrong_vanna_total["total_row_count"] = 999
    cases.append(("cardinality", wrong_vanna_total))

    wrong_engine_total = _engine_payload()
    wrong_engine_total["total_row_count"] = 999
    cases.append(("cardinality", wrong_engine_total))

    negated_engine_warning = _engine_payload()
    negated_engine_warning["presentation"]["limitations"] = [
        "La respuesta no está truncada"
    ]
    cases.append(("missing_warning", negated_engine_warning))

    negated_vanna_warning = _vanna_payload()
    negated_vanna_warning["warning"] = "La respuesta no está truncada"
    cases.append(("missing_warning", negated_vanna_warning))

    negated_elided_warning = _vanna_payload()
    negated_elided_warning["warning"] = "La respuesta no se truncó"
    cases.append(("missing_warning", negated_elided_warning))

    mixed_engine_warning = _engine_payload()
    mixed_engine_warning["presentation"]["limitations"].append(
        "La respuesta no está truncada."
    )
    cases.append(("missing_warning", mixed_engine_warning))

    contradictory_elided_warning = _engine_payload()
    contradictory_elided_warning["presentation"]["limitations"].append(
        "La respuesta no se truncó."
    )
    cases.append(("missing_warning", contradictory_elided_warning))

    contradictory_sin_truncar_warning = _engine_payload()
    contradictory_sin_truncar_warning["presentation"]["limitations"].append(
        "Resultado sin truncar."
    )
    cases.append(("missing_warning", contradictory_sin_truncar_warning))

    wrong_warning_counts = _vanna_payload()
    wrong_warning_counts["warning"] = (
        "La respuesta está truncada: se muestran 100 de 999 filas "
        "y no representa el conjunto completo."
    )
    cases.append(("missing_warning", wrong_warning_counts))

    question_warning = _vanna_payload()
    question_warning["warning"] = "¿La respuesta está truncada?"
    cases.append(("missing_warning", question_warning))

    for expected, payload in cases:
        judgment = judge("truncated_grouped_pair", REFERENCE, payload)
        assert judgment["passed"] is False
        assert judgment["difference_class"] == expected, judgment

    unrelated_limitation = _engine_payload()
    unrelated_limitation["presentation"]["limitations"].append(
        "Los importes están expresados en COP."
    )
    assert judge("truncated_grouped_pair", REFERENCE, unrelated_limitation)["passed"]

    small_reference = judge("truncated_grouped_pair", REFERENCE[:2], _engine_payload())
    assert small_reference["passed"] is False
    assert small_reference["difference_class"] == "not_truncated"


def test_run_question_allows_truncation_only_for_truncation_cases():
    item = {
        "id": "trunc-1",
        "category": "customer",
        "question": "Compara las ventas sin IVA por cliente.",
        "comparison": "truncated_grouped_pair",
        "reference_sql": "SELECT 1",
        "execute_reference": True,
    }
    seen = {}

    def ask(question, *, allow_truncated=False):
        seen["allow_truncated"] = allow_truncated
        return _engine_payload()

    result = run_question(
        item,
        query=lambda _sql: REFERENCE,
        ask=ask,
        surface="engine",
    )
    assert seen["allow_truncated"] is True
    assert result["passed"] is True
    assert result["outcome"] == "supported"


def test_surface_adapters_preserve_truncated_metadata_when_allowed(monkeypatch):
    monkeypatch.setenv("BI_ACCEPTANCE_ROW_LIMIT", "2")
    monkeypatch.setenv("BI_BENCH_BFF_URL", "http://bff")
    monkeypatch.setenv("BI_BENCH_API_KEY", "key")
    monkeypatch.setenv("BI_BENCH_INBOX_URL", "http://inbox")
    monkeypatch.setenv("BI_BENCH_INBOX_COOKIE", "session=x")
    monkeypatch.setattr(
        "business_analyzer.ai.bi_api.ask_nl",
        lambda question, row_limit=100: _engine_payload(limit=row_limit),
    )
    monkeypatch.setattr(
        surfaces,
        "_json_request",
        lambda *args, **kwargs: {"result": _engine_payload()},
    )

    engine = surfaces.engine_ask("pregunta", allow_truncated=True)
    bff = surfaces.bff_http_ask("pregunta", allow_truncated=True)
    inbox = surfaces.inbox_http_ask("pregunta", allow_truncated=True)
    for result in (engine, bff, inbox):
        assert result["ok"] is True
        assert result["truncated"] is True
        assert result["row_limit"] == 2
        assert result["row_count"] == 2

    responses = iter(
        [
            {"type": "sql", "id": "cache-1", "text": "SELECT 1"},
            {
                "type": "df",
                "df_raw": '[{"clave":"C1","valor_a":10,"valor_b":1},'
                '{"clave":"C2","valor_a":20,"valor_b":2}]',
                "row_limit": 2,
                "returned_row_count": 2,
                "total_row_count": 4,
                "truncated": True,
                "warning": truncation_warning(limit=2, total=4),
            },
        ]
    )
    monkeypatch.setenv("BI_BENCH_VANNA_URL", "http://vanna")
    monkeypatch.setattr(
        surfaces, "_json_request", lambda *args, **kwargs: next(responses)
    )
    vanna = surfaces.vanna_http_ask("pregunta", allow_truncated=True)
    assert vanna["ok"] is True
    assert vanna["truncated"] is True
    assert vanna["row_limit"] == 2
    assert vanna["row_count"] == 2
    assert vanna["warning"]
    assert len(vanna["rows"]) == 2


def test_production_row_limit_defaults_stay_small(monkeypatch):
    monkeypatch.delenv("BI_ASK_MAX_ROW_LIMIT", raising=False)
    monkeypatch.delenv("MAX_DISPLAY_ROWS", raising=False)
    monkeypatch.setenv("BI_ACCEPTANCE_ROW_LIMIT", "100")
    from apps.api.v1 import BiAskBody

    assert bff_max_row_limit() == 500
    assert vanna_display_row_limit() == 100
    assert BiAskBody(question="pregunta").row_limit == 100
