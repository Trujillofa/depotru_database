"""R25 row-limit validation and truncation rejection."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from business_analyzer.bi_acceptance import surfaces
from business_analyzer.core.query_cache import (
    QUERY_CACHE_VERSION,
    MemoryQueryCache,
    create_query_cache,
)
from business_analyzer.core.row_limits import (
    RowLimitConfigurationError,
    acceptance_row_limit,
    bff_max_row_limit,
    validate_live_limits,
    vanna_display_row_limit,
)


def test_bi_ask_body_reads_bff_limit_dynamically(monkeypatch):
    from apps.api.v1 import BiAskBody

    monkeypatch.delenv("BI_ASK_MAX_ROW_LIMIT", raising=False)
    assert BiAskBody(question="pregunta", row_limit=500).row_limit == 500
    with pytest.raises(ValidationError):
        BiAskBody(question="pregunta", row_limit=5001)

    monkeypatch.setenv("BI_ASK_MAX_ROW_LIMIT", "5000")
    assert BiAskBody(question="pregunta", row_limit=5000).row_limit == 5000


def test_bi_ask_body_rejects_invalid_or_excessive_limit_configuration(monkeypatch):
    from apps.api.v1 import BiAskBody

    for raw in ("abc", "0", "-1", "50001"):
        monkeypatch.setenv("BI_ASK_MAX_ROW_LIMIT", raw)
        with pytest.raises(ValidationError):
            BiAskBody(question="pregunta", row_limit=100)


def test_validate_live_limits_requires_aligned_staging_values(monkeypatch):
    monkeypatch.setenv("BI_ACCEPTANCE_ROW_LIMIT", "5000")
    monkeypatch.setenv("BI_ASK_MAX_ROW_LIMIT", "500")
    monkeypatch.setenv("MAX_DISPLAY_ROWS", "100")
    with pytest.raises(RowLimitConfigurationError):
        validate_live_limits(["bff_http"])
    with pytest.raises(RowLimitConfigurationError):
        validate_live_limits(["inbox_http"])
    with pytest.raises(RowLimitConfigurationError):
        validate_live_limits(["vanna_http"])

    monkeypatch.setenv("BI_ASK_MAX_ROW_LIMIT", "5000")
    monkeypatch.setenv("MAX_DISPLAY_ROWS", "5000")
    limits = validate_live_limits(["engine", "vanna_http", "bff_http", "inbox_http"])
    assert limits == {
        "acceptance_row_limit": 5000,
        "bff_max_row_limit": 5000,
        "vanna_display_max_rows": 5000,
    }


@pytest.mark.parametrize("raw", ["abc", "0", "-5", "50001"])
def test_row_limit_env_rejects_invalid_and_excessive(monkeypatch, raw):
    monkeypatch.setenv("BI_ACCEPTANCE_ROW_LIMIT", raw)
    monkeypatch.setenv("BI_ASK_MAX_ROW_LIMIT", raw)
    monkeypatch.setenv("MAX_DISPLAY_ROWS", raw)
    with pytest.raises(RowLimitConfigurationError):
        acceptance_row_limit()
    with pytest.raises(RowLimitConfigurationError):
        bff_max_row_limit()
    with pytest.raises(RowLimitConfigurationError):
        vanna_display_row_limit()


def test_engine_acceptance_rejects_truncated_payload(monkeypatch):
    monkeypatch.setenv("BI_ACCEPTANCE_ROW_LIMIT", "10")
    monkeypatch.setattr(
        "business_analyzer.ai.bi_api.ask_nl",
        lambda question, row_limit=100: {
            "ok": True,
            "rows": [],
            "row_count": 10,
            "total_row_count": 20,
            "truncated": True,
        },
    )
    result = surfaces.engine_ask("pregunta")
    assert result["ok"] is False
    assert result["failure_kind"] == "truncated"
    assert result["total_row_count"] == 20


def test_bff_and_inbox_acceptance_reject_truncated_payload(monkeypatch):
    monkeypatch.setenv("BI_BENCH_BFF_URL", "http://bff")
    monkeypatch.setenv("BI_BENCH_API_KEY", "key")
    monkeypatch.setenv("BI_BENCH_INBOX_URL", "http://inbox")
    monkeypatch.setenv("BI_BENCH_INBOX_COOKIE", "session=x")
    monkeypatch.setattr(
        surfaces,
        "_json_request",
        lambda *args, **kwargs: {
            "result": {
                "ok": True,
                "rows": [],
                "row_count": 100,
                "total_row_count": 3312,
                "truncated": True,
            }
        },
    )
    for ask in (surfaces.bff_http_ask, surfaces.inbox_http_ask):
        result = ask("pregunta")
        assert result["ok"] is False
        assert result["failure_kind"] == "truncated"
        assert result["total_row_count"] == 3312


def test_vanna_acceptance_rejects_truncated_payload(monkeypatch):
    monkeypatch.setenv("BI_BENCH_VANNA_URL", "http://vanna")
    responses = iter(
        [
            {"type": "sql", "id": "cache-1", "text": "SELECT 1"},
            {
                "type": "df",
                "df_raw": "[]",
                "truncated": True,
                "returned_row_count": 100,
                "total_row_count": 3312,
            },
        ]
    )
    monkeypatch.setattr(
        surfaces, "_json_request", lambda *args, **kwargs: next(responses)
    )
    result = surfaces.vanna_http_ask("pregunta")
    assert result["ok"] is False
    assert result["failure_kind"] == "truncated"
    assert result["total_row_count"] == 3312


def test_cache_namespace_prevents_legacy_sql_reuse(monkeypatch):
    monkeypatch.delenv("BI_QUERY_CACHE_VERSION", raising=False)
    monkeypatch.delenv("CACHE_BACKEND", raising=False)
    cache = create_query_cache(60)
    assert cache._normalize("ventas") == f"{QUERY_CACHE_VERSION}:ventas"
    cache.set("ventas", "SELECT SUM(TotalSinIva) FROM banco_datos")
    assert cache.get("ventas") == "SELECT SUM(TotalSinIva) FROM banco_datos"
    legacy = MemoryQueryCache(ttl=60)
    legacy.set("ventas", "SELECT 'legacy'")
    assert legacy.get("ventas") == "SELECT 'legacy'"
