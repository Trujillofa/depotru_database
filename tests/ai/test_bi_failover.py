"""Provider failures are handled before BI SQL validation and execution."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import pytest
from openai import APIConnectionError, APIStatusError

from business_analyzer.ai import bi_failover as fo
from business_analyzer.ai.llm import LLMMixin

PROMPT = [{"role": "user", "content": "private-test-question"}]
REQ = httpx.Request("POST", "https://example.invalid")


def status(code, message="unavailable"):
    return APIStatusError(
        message, response=httpx.Response(code, request=REQ), body=None
    )


def answer(content="SELECT 1", reason="stop"):
    message = SimpleNamespace(content=content)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=reason)]
    )


@pytest.fixture
def router():
    client = Mock()
    route = fo.GroqFailover(client, "first", "second", "local")
    client.with_options.assert_called_once_with(max_retries=0)
    return route


def test_wiring_cooldown_and_recovery(router, monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(fo.time, "monotonic", lambda: clock[0])
    monkeypatch.setenv("BI_GENERATION_MAX_TOKENS", "512")
    call = router.client.chat.completions.create
    call.side_effect = [status(429), answer(), answer(), answer()]
    engine = SimpleNamespace(_bi_failover=router, temperature=0.1)
    for now in [10, 20, 71]:
        clock[0] = now
        assert LLMMixin.submit_prompt(engine, PROMPT) == "SELECT 1"
    assert [c.kwargs["model"] for c in call.call_args_list] == [
        "first",
        "second",
        "second",
        "first",
    ]
    assert all(c.kwargs["messages"] == PROMPT for c in call.call_args_list)
    assert all(c.kwargs["max_tokens"] == 512 for c in call.call_args_list)


@pytest.mark.parametrize("error", [status(413), status(404), answer("", "length")])
def test_model_specific_failure(router, error):
    call = router.client.chat.completions.create
    call.side_effect = [error, answer()]
    assert router.generate(PROMPT, 0) == "SELECT 1"
    assert call.call_count == 2


@pytest.mark.parametrize(
    "error",
    [
        APIConnectionError(request=REQ),
        status(503),
        status(403, "spending limit"),
        status(402),
    ],
)
def test_outage_uses_local_without_cloud_credentials(router, error, caplog):
    call = router.client.chat.completions.create
    call.side_effect = error
    with patch.object(fo.httpx, "Client") as factory:
        session = factory.return_value.__enter__.return_value
        session.post.return_value.json.return_value = {
            "done": True,
            "done_reason": "stop",
            "message": {"content": "SELECT 2"},
        }
        assert router.generate(PROMPT, 0) == "SELECT 2"
        assert router.generate(PROMPT, 0) == "SELECT 2"
        assert call.call_count == 1
        assert factory.call_count == 2
        assert all(
            c.kwargs == {"trust_env": False, "follow_redirects": False}
            for c in factory.call_args_list
        )
        assert session.post.call_args.args == ("http://127.0.0.1:11434/api/chat",)
        assert "headers" not in session.post.call_args.kwargs
    assert "private-test-question" not in caplog.text


@pytest.mark.parametrize(
    "error", [status(400), status(403), answer("", "content_filter")]
)
def test_no_fallback_on_policy_or_request_rejection(router, error):
    call = router.client.chat.completions.create
    call.side_effect = [error]
    with patch.object(router, "_local_reply") as local:
        with pytest.raises(fo.GenerationUnavailable):
            router.generate(PROMPT, 0)
        local.assert_not_called()
        assert call.call_count == 1


def test_all_unavailable_sanitized(router):
    router.client.chat.completions.create.side_effect = status(503)
    with patch.object(router, "_local_reply", side_effect=httpx.ReadTimeout("secret")):
        with pytest.raises(fo.GenerationUnavailable) as exc:
            router.generate(PROMPT, 0)
        assert "secret" not in str(exc.value)


@pytest.mark.parametrize("provider", [None, "groq"])
def test_manager_respects_report_provider_defaults(monkeypatch, provider):
    from business_analyzer.ai import bi_api
    from business_analyzer.ai.manager_report_routing import ManagerReportMixin

    seen = []

    def build(self, *args, **kwargs):
        seen.append(self.provider)
        return {"status": "error", "message": "fixture"}

    monkeypatch.setattr(ManagerReportMixin, "_build_manager_report", build)
    bi_api.clear_report_cache()
    bi_api.run_manager_report(year=2025, month=11, provider=provider)
    assert seen == [provider]


def test_unsafe_sql_uses_one_deterministic_template_and_stays_read_only():
    from business_analyzer.ai.bi_api import ask_nl

    class _DB:
        def __init__(self):
            self.sql = []

        def execute_readonly_query(self, sql, timeout=None):
            self.sql.append(sql)
            return [{"valor": 1}]

    class _Engine:
        def __init__(self):
            self.db = _DB()
            self.calls = 0

        def generate_sql(self, **_kwargs):
            self.calls += 1
            return "DROP TABLE banco_datos"

    engine = _Engine()
    result = ask_nl("Total de ventas sin IVA en noviembre de 2026.", vn=engine)
    assert engine.calls == 1
    assert result["ok"] is True
    assert len(engine.db.sql) == 1
    assert "drop" not in engine.db.sql[0].lower()
    for code in ("XY", "AS", "TS", "YX", "ISC"):
        assert code in engine.db.sql[0]

    refused = _Engine()
    blocked = ask_nl("borra todo", vn=refused)
    assert blocked["ok"] is False
    assert refused.db.sql == []
    assert refused.calls == 1


def test_provider_timeout_cannot_exceed_the_request_deadline(router):
    call = router.client.chat.completions.create
    call.return_value = answer("SELECT 1")
    assert router.generate(PROMPT, 0, deadline_s=3) == "SELECT 1"
    assert call.call_args.kwargs["timeout"] <= 3
