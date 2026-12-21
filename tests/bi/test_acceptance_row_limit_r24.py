"""Acceptance adapters request full bounded results, not the UI 100-row cap."""

from business_analyzer.bi_acceptance import surfaces


def test_engine_acceptance_requests_configured_row_limit(monkeypatch):
    seen = {}

    def fake_ask(question, **kwargs):
        seen["question"] = question
        seen.update(kwargs)
        return {"ok": True, "rows": []}

    monkeypatch.setenv("BI_ACCEPTANCE_ROW_LIMIT", "4321")
    monkeypatch.setattr("business_analyzer.ai.bi_api.ask_nl", fake_ask)
    assert surfaces.engine_ask("pregunta")["ok"] is True
    assert seen == {"question": "pregunta", "row_limit": 4321}


def test_bff_and_inbox_acceptance_forward_row_limit(monkeypatch):
    bodies = []

    def fake_request(_url, *, method, timeout_s, headers=None, body=None):
        bodies.append(body)
        return {"result": {"ok": True, "rows": []}}

    monkeypatch.setenv("BI_ACCEPTANCE_ROW_LIMIT", "4321")
    monkeypatch.setenv("BI_BENCH_BFF_URL", "http://bff")
    monkeypatch.setenv("BI_BENCH_API_KEY", "key")
    monkeypatch.setenv("BI_BENCH_INBOX_URL", "http://inbox")
    monkeypatch.setenv("BI_BENCH_INBOX_COOKIE", "session=x")
    monkeypatch.setattr(surfaces, "_json_request", fake_request)
    assert surfaces.bff_http_ask("pregunta")["ok"] is True
    assert surfaces.inbox_http_ask("pregunta")["ok"] is True
    assert bodies == [
        {"question": "pregunta", "row_limit": 4321},
        {"question": "pregunta", "row_limit": 4321},
    ]
