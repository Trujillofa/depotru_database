"""Vanna HTTP and BFF use the same deterministic refusals and provider codes."""

import os
import sys
from urllib.parse import quote

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../src"))

from business_analyzer.ai.bi_api import ask_nl
from business_analyzer.ai.bi_failover import GenerationUnavailable
from business_analyzer.ai.flask_app import SmartVannaFlaskApp
from business_analyzer.bi_acceptance.compare import judge


class _StubVanna:
    run_sql_is_set = True
    provider = "groq"

    def __init__(self):
        self.calls = 0
        self.failure_code = None

    def generate_sql(self, question, allow_llm_to_see_data=True, **kwargs):
        self.calls += 1
        if self.failure_code:
            raise GenerationUnavailable("temporal", code=self.failure_code)
        return "SELECT 1 AS valor"

    def pop_manager_report_result(self):
        return None

    def is_sql_valid(self, sql):
        return bool(sql)

    def run_sql(self, sql):
        return pd.DataFrame({"valor": [1]})

    def should_generate_chart(self, df):
        return False

    def route_manager_report_question(self, question):
        return None


def _client(vn):
    app = SmartVannaFlaskApp(vn, chart=False)
    app.flask_app.config["TESTING"] = True
    return app, app.flask_app.test_client()


def test_vanna_flask_refusal_does_not_call_model():
    vn = _StubVanna()
    _app, client = _client(vn)
    question = "¿Cuál es la cartera total de la compañía hoy?"
    response = client.get(f"/api/v0/generate_sql?question={quote(question)}")
    payload = response.get_json()
    assert response.status_code == 200
    assert payload["type"] == "error"
    assert payload["ok"] is False
    assert payload["failure_kind"] == "missing"
    assert payload["error"]
    assert vn.calls == 0


def test_vanna_exclusion_answer_is_structured_and_accepted():
    vn = _StubVanna()
    _app, client = _client(vn)
    question = "¿Puedo incluir el documento XY en las ventas de noviembre de 2026?"
    response = client.get(f"/api/v0/generate_sql?question={quote(question)}")
    payload = response.get_json()
    assert payload["type"] == "text"
    assert payload["ok"] is True
    assert "excluyen" in payload["text"].lower()
    for code in ("XY", "AS", "TS", "YX", "ISC"):
        assert code in payload["text"]
    judged = judge(
        "exclusion_enforced",
        None,
        {"ok": True, "type": "text", "text": payload["text"]},
    )
    assert judged["passed"] is True
    assert vn.calls == 0


def test_vanna_provider_failure_is_structured_without_details():
    vn = _StubVanna()
    vn.failure_code = "quota"
    _app, client = _client(vn)
    response = client.get(
        "/api/v0/generate_sql?question=" + quote("ventas sin IVA noviembre de 2026")
    )
    payload = response.get_json()
    assert payload["type"] == "error"
    assert payload["ok"] is False
    assert payload["failure_kind"] == "ai"
    assert payload["provider_failure"] == "quota"
    assert "temporal" not in payload["error"]
    assert "quota" not in payload["error"]
    assert vn.calls == 1


def test_vanna_http_adapter_recognizes_structured_refusal(monkeypatch):
    from business_analyzer.bi_acceptance import surfaces

    monkeypatch.setenv("BI_BENCH_VANNA_URL", "http://vanna")
    calls = []

    def fake_request(url, **kwargs):
        calls.append(url)
        return {
            "type": "error",
            "ok": False,
            "failure_kind": "unavailable",
            "error": "Faltan datos.",
        }

    monkeypatch.setattr(surfaces, "_json_request", fake_request)
    result = surfaces.vanna_http_ask("¿Cuál es la cartera total?")
    assert result["ok"] is False
    assert result["failure_kind"] == "unavailable"
    assert len(calls) == 1
    assert all("/run_sql" not in url for url in calls)


def test_vanna_http_adapter_propagates_provider_failure(monkeypatch):
    from business_analyzer.bi_acceptance import surfaces

    monkeypatch.setenv("BI_BENCH_VANNA_URL", "http://vanna")
    monkeypatch.setattr(
        surfaces,
        "_json_request",
        lambda *_args, **_kwargs: {
            "type": "error",
            "ok": False,
            "failure_kind": "ai",
            "provider_failure": "quota",
        },
    )
    result = surfaces.vanna_http_ask("ventas sin IVA noviembre de 2026")
    assert result["ok"] is False
    assert result["failure_kind"] == "ai"
    assert result["provider_failure"] == "quota"


def test_bff_engine_and_vanna_share_business_refusal_classification():
    class Engine:
        def __init__(self):
            self.calls = 0

        def generate_sql(self, **_kwargs):
            self.calls += 1
            raise AssertionError("model must not run for refused question")

    engine = Engine()
    result = ask_nl("¿Cuál es la cartera total de la compañía hoy?", vn=engine)
    assert result["ok"] is False
    assert result["failure_kind"] == "missing"
    assert engine.calls == 0


def test_bff_engine_preserves_provider_failure_code_without_details():
    class Engine:
        def generate_sql(self, **_kwargs):
            raise GenerationUnavailable("secret provider body", code="quota")

    result = ask_nl("Ventas por empleado en noviembre de 2026", vn=Engine())
    assert result["ok"] is False
    assert result["failure_kind"] == "ai"
    assert result["provider_failure"] == "quota"
    assert "secret" not in result["error"]
    assert "quota" not in result["error"]


def test_vanna_http_refusal_judges_as_correct_acceptance():
    from business_analyzer.bi_acceptance import surfaces

    vn = _StubVanna()
    _app, client = _client(vn)
    question = "¿Cuál es la cartera total de la compañía hoy?"
    payload = client.get(f"/api/v0/generate_sql?question={quote(question)}").get_json()
    judged = judge(
        "unavailable",
        None,
        payload,
        expect_failure="missing",
    )
    assert judged["passed"] is True
    assert surfaces.SURFACES == (
        "engine",
        "vanna_http",
        "bff_http",
        "inbox_http",
    )
