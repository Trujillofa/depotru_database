"""Tests for SmartVannaFlaskApp chart cache routes."""

import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../src"))

from business_analyzer.ai.flask_app import SmartVannaFlaskApp
from business_analyzer.ai.formatting import QueryResult, format_dataframe


class _StubVanna:
    run_sql_is_set = True
    provider = object()

    def run_sql_result(self, sql: str):
        raw = pd.DataFrame(
            {
                "Año": [2026, 2025],
                "Mes": [7, 10],
                "Nombre_Mes": ["July", "October"],
                "Ventas_Totales": [3_182_633.0, 168_369_055.0],
            }
        )
        return QueryResult(raw=raw, display=format_dataframe(raw.copy()))

    def run_sql(self, sql: str):
        return self.run_sql_result(sql).display

    def should_generate_chart(self, df: pd.DataFrame) -> bool:
        return not df.empty

    def generate_plotly_code(self, question, sql, df_metadata, **kwargs):
        return "smart-code"

    def get_plotly_figure(self, plotly_code, df, dark_mode=False, **kwargs):
        from business_analyzer.ai.charts import build_smart_figure

        fig = build_smart_figure(df, question=kwargs.get("question"))
        assert fig is not None
        assert max(fig.data[0].y) > 100_000_000
        return fig


@pytest.fixture
def flask_client():
    app = SmartVannaFlaskApp(_StubVanna(), chart=True)
    app.flask_app.config["TESTING"] = True
    with app.flask_app.test_client() as client:
        yield client, app


class _ManyRowStubVanna(_StubVanna):
    def run_sql_result(self, sql: str):
        raw = pd.DataFrame(
            {
                "Producto": [f"PRODUCTO {i}" for i in range(1, 16)],
                "Ventas": [float(i * 1_000_000) for i in range(1, 16)],
            }
        )
        return QueryResult(raw=raw, display=format_dataframe(raw.copy()))


@pytest.fixture
def many_row_flask_client():
    app = SmartVannaFlaskApp(_ManyRowStubVanna(), chart=True)
    app.flask_app.config["TESTING"] = True
    with app.flask_app.test_client() as client:
        yield client, app


class TestSmartVannaFlaskApp:
    def test_health_endpoint_returns_json_status(self, flask_client):
        client, _app = flask_client
        response = client.get("/health")
        assert response.status_code == 200
        assert response.is_json
        assert response.get_json() == {"status": "ok"}

    def test_root_still_serves_html(self, flask_client):
        client, _app = flask_client
        response = client.get("/")
        assert response.status_code == 200
        assert not response.is_json

    def test_run_sql_returns_up_to_max_display_rows(self, many_row_flask_client):
        client, app = many_row_flask_client
        cache_id = app.cache.generate_id(question="productos euroceramica")
        app.cache.set(id=cache_id, field="sql", value="SELECT TOP 15 1")

        response = client.get(f"/api/v0/run_sql?id={cache_id}")
        assert response.status_code == 200
        payload = response.get_json()
        rows = json.loads(payload["df"])
        assert len(rows) == 15

    def test_run_sql_reports_truncation_metadata(
        self, many_row_flask_client, monkeypatch
    ):
        monkeypatch.setenv("MAX_DISPLAY_ROWS", "5")
        client, app = many_row_flask_client
        cache_id = app.cache.generate_id(question="productos euroceramica")
        app.cache.set(id=cache_id, field="sql", value="SELECT TOP 15 1")

        response = client.get(f"/api/v0/run_sql?id={cache_id}")
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["row_limit"] == 5
        assert payload["returned_row_count"] == 5
        assert payload["total_row_count"] == 15
        assert payload["truncated"] is True
        assert "truncada" in str(payload["warning"]).lower()
        assert len(json.loads(payload["df_raw"])) == 5

    def test_patched_vanna_js_displays_truncation_warning(self):
        from business_analyzer.ai.flask_app import patched_vanna_js_content

        script = patched_vanna_js_content()
        assert 'if(R.truncated)Se({type:"text",id:R.id,text:R.warning||' in script
        assert 'if(T.truncated)Se({type:"text",id:T.id,text:T.warning||' in script

    def test_run_sql_caches_df_raw(self, flask_client):
        client, app = flask_client
        cache_id = app.cache.generate_id(question="ventas cemex")
        app.cache.set(id=cache_id, field="sql", value="SELECT 1")

        response = client.get(f"/api/v0/run_sql?id={cache_id}")
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["should_generate_chart"] is True
        raw_rows = json.loads(payload["df_raw"])
        assert raw_rows[0]["Ventas_Totales"] == 3_182_633.0

        df_raw = app.cache.get(id=cache_id, field="df_raw")
        assert df_raw is not None
        assert float(df_raw["Ventas_Totales"].iloc[0]) > 3_000_000

    def test_generate_plotly_uses_cached_df_raw(self, flask_client):
        client, app = flask_client
        cache_id = app.cache.generate_id(question="ventas cemex")
        app.cache.set(id=cache_id, field="sql", value="SELECT 1")
        client.get(f"/api/v0/run_sql?id={cache_id}")

        app.cache.set(id=cache_id, field="question", value="ventas cemex mes a mes")

        response = client.get(f"/api/v0/generate_plotly_figure?id={cache_id}")
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["type"] == "plotly_figure"
        fig = json.loads(payload["fig"])
        assert fig["data"]
        assert max(fig["data"][0]["y"]) > 100_000_000
        plotly_code = app.cache.get(id=cache_id, field="plotly_code")
        assert plotly_code and "px.bar" in plotly_code
        assert "bdata" not in payload["fig"]


class _ConcurrentStubVanna(_StubVanna):
    """Deliberately writes a shared scratchpad while two requests overlap."""

    def __init__(self):
        self._a_started = threading.Event()
        self._b_entered = threading.Event()
        self._last_result_df = None

    def run_sql_result(self, sql: str):
        marker = sql.rsplit(" ", 1)[-1]
        raw = pd.DataFrame(
            {"marker": [marker], "amount": [1.25 if marker == "A" else 2.5]}
        )
        self._last_result_df = raw
        if marker == "A":
            self._a_started.set()
            assert self._b_entered.wait(5), "concurrent test barrier timed out"
        else:
            assert self._a_started.wait(5), "concurrent test barrier timed out"
            self._b_entered.set()
        return QueryResult(raw=raw, display=format_dataframe(raw.copy()))


def test_concurrent_run_sql_isolates_responses_and_cached_raw_frames():
    app = SmartVannaFlaskApp(_ConcurrentStubVanna(), chart=True)
    app.flask_app.config["TESTING"] = True
    query_ids = {}
    for marker in ("A", "B"):
        query_id = app.cache.generate_id(question=f"query {marker}")
        app.cache.set(id=query_id, field="sql", value=f"SELECT {marker}")
        query_ids[marker] = query_id

    def call(marker: str):
        with app.flask_app.test_client() as client:
            response = client.get(f"/api/v0/run_sql?id={query_ids[marker]}")
        return marker, response

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = dict(pool.map(call, ("A", "B")))

    for marker, response in results.items():
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["type"] == "df"
        assert json.loads(payload["df"])[0]["marker"] == marker
        assert json.loads(payload["df_raw"])[0]["marker"] == marker
        cached_display = app.cache.get(id=query_ids[marker], field="df")
        cached_raw = app.cache.get(id=query_ids[marker], field="df_raw")
        assert cached_display["marker"].iloc[0] == marker
        assert cached_raw["marker"].iloc[0] == marker
