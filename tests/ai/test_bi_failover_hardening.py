"""Extra failover cases: timeouts, malformed replies, SQL is never executed."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import pytest
from openai import APIStatusError

from business_analyzer.ai import bi_failover as fo
from business_analyzer.ai.bi_telemetry import reset, snapshot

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
    reset()
    client = Mock()
    route = fo.GroqFailover(client, "first", "second", "local")
    return route


@pytest.mark.parametrize(
    "error",
    [TimeoutError("timed out"), status(401), status(500), status(408)],
)
def test_timeout_auth_and_server_errors_use_local(router, error):
    router.client.chat.completions.create.side_effect = error
    with patch.object(router, "_local_reply", return_value="SELECT 9") as local:
        assert router.generate(PROMPT, 0) == "SELECT 9"
    local.assert_called_once()
    assert "private-test-question" not in snapshot().__repr__()


def test_malformed_completion_tries_next_model(router):
    call = router.client.chat.completions.create
    call.side_effect = [SimpleNamespace(choices=[]), answer("SELECT 4")]
    assert router.generate(PROMPT, 0) == "SELECT 4"
    assert call.call_count == 2


def test_dns_failure_does_not_retry_storm(router):
    call = router.client.chat.completions.create
    call.side_effect = fo.APIConnectionError(request=REQ)
    with patch.object(router, "_local_reply", return_value="SELECT 5"):
        assert router.generate(PROMPT, 0) == "SELECT 5"
        assert router.generate(PROMPT, 0) == "SELECT 5"
    assert call.call_count == 1
    assert router.snapshot()["state"] == "open"


def test_deadline_skips_local_when_clock_is_exhausted(router, monkeypatch):
    clock = {"now": 0.0}
    monkeypatch.setattr(fo.time, "monotonic", lambda: clock["now"])

    def expire(*_args, **_kwargs):
        clock["now"] = 100
        raise TimeoutError("slow")

    router.client.chat.completions.create.side_effect = expire
    with patch.object(router, "_local_reply") as local:
        with pytest.raises(fo.GenerationUnavailable):
            router.generate(PROMPT, 0, deadline_s=46)
        local.assert_not_called()


def test_failover_has_no_sql_execution_method(router):
    assert not hasattr(router, "run_sql")
    assert not hasattr(router, "execute_query")


def test_unexpected_provider_error_is_spanish_and_hides_detail(router):
    router.client.chat.completions.create.side_effect = RuntimeError("sk-secret-value")
    with pytest.raises(fo.GenerationUnavailable) as exc:
        router.generate(PROMPT, 0)
    assert "sk-secret-value" not in str(exc.value)
    assert "no disponible" in str(exc.value).lower() or "Groq" in str(exc.value)
