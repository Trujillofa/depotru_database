"""BFF /v1/bi routes: scope gates, read-only NL, mocked report runners."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def bff_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("PLATFORM_API_KEYS", "saleskey:sales,pub:public,b2bkey:b2b")
    from apps.api.bff import create_app

    return TestClient(create_app())


@pytest.mark.unit
def test_bi_ask_rejects_non_select():
    from business_analyzer.ai.bi_api import is_read_only_sql

    assert is_read_only_sql("SELECT 1") is True
    assert is_read_only_sql("WITH x AS (SELECT 1 AS a) SELECT * FROM x") is True
    assert is_read_only_sql("DELETE FROM banco_datos") is False
    assert is_read_only_sql("SELECT 1; DROP TABLE t") is False
    assert is_read_only_sql("EXEC xp_cmdshell 'dir'") is False


@pytest.mark.unit
def test_bi_ask_rejects_write_sql():
    from business_analyzer.ai import bi_api

    class FakeVn:
        def generate_sql(self, question, allow_llm_to_see_data=False):
            return "DELETE FROM banco_datos WHERE 1=1"

        def run_sql(self, sql=None, **kwargs):
            raise AssertionError("must not run")

    out = bi_api.ask_nl("borra todo", vn=FakeVn())
    assert out["ok"] is False
    assert "lectura" in out["error"].lower() or "SELECT" in out["error"]


@pytest.mark.unit
def test_bi_recommended_requires_bi_scope(bff_client: TestClient, monkeypatch):
    from business_analyzer.ai import bi_api

    monkeypatch.setattr(
        bi_api, "list_recommended_reports", lambda: {"items": [{"id": "kpi"}]}
    )
    denied = bff_client.get("/v1/bi/reports/recommended", headers={"X-API-Key": "pub"})
    assert denied.status_code == 403

    ok = bff_client.get("/v1/bi/reports/recommended", headers={"X-API-Key": "saleskey"})
    assert ok.status_code == 200
    assert ok.json()["audience"] == "sales"
    assert ok.json()["reports"]["items"][0]["id"] == "kpi"


@pytest.mark.unit
def test_bi_kpi_route_mocked(bff_client: TestClient, monkeypatch):
    from business_analyzer.ai import bi_api

    monkeypatch.setattr(
        bi_api,
        "run_kpi_board",
        lambda **kwargs: {
            "type": "kpi_board",
            "status_text": "ok",
            "iso_year": kwargs["iso_year"],
            "iso_week": kwargs["iso_week"],
        },
    )
    resp = bff_client.post(
        "/v1/bi/reports/kpi",
        json={"iso_year": 2026, "iso_week": 10},
        headers={"X-API-Key": "saleskey"},
    )
    assert resp.status_code == 200
    assert resp.json()["result"]["type"] == "kpi_board"


@pytest.mark.unit
def test_bi_ask_route_mocked(bff_client: TestClient, monkeypatch):
    from business_analyzer.ai import bi_api

    monkeypatch.setattr(
        bi_api,
        "ask_nl",
        lambda question, row_limit=100: {
            "type": "df",
            "ok": True,
            "sql": "SELECT 1 AS n",
            "columns": ["n"],
            "rows": [{"n": 1}],
            "row_count": 1,
        },
    )
    resp = bff_client.post(
        "/v1/bi/ask",
        json={"question": "ventas de hoy"},
        headers={"X-API-Key": "saleskey"},
    )
    assert resp.status_code == 200
    assert resp.json()["result"]["ok"] is True


@pytest.mark.unit
def test_openapi_includes_bi_paths(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLATFORM_API_KEYS", "saleskey:sales,b2bkey:b2b")
    from apps.api.bff import create_app

    paths = set(create_app().openapi()["paths"])
    assert "/v1/bi/ask" in paths
    assert "/v1/bi/reports/recommended" in paths
    assert "/v1/bi/reports/manager" in paths
    assert "/v1/bi/reports/kpi" in paths
    assert "/v1/bi/reports/rotacion" in paths
    assert "/v1/bi/reports/cartera" in paths
    assert "/v1/bi/reports/invoice" in paths
    assert "/v1/bi/reports/brand" in paths
