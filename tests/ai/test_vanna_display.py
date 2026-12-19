"""Tests for Vanna web UI display formatting."""

import pandas as pd
import pytest

from business_analyzer.ai.charts import _normalize_chart_dtypes
from business_analyzer.ai.formatting import coerce_chart_dataframe, format_dataframe


class TestEnhancedVannaDisplay:
    @pytest.fixture
    def enhanced_vanna(self, monkeypatch):
        from vanna.legacy.chromadb.chromadb_vector import ChromaDB_VectorStore
        from vanna.legacy.openai import OpenAI_Chat

        from business_analyzer.ai import base
        from vanna_grok import EnhancedAIVanna

        monkeypatch.setattr(
            ChromaDB_VectorStore, "__init__", lambda self, config=None: None
        )
        monkeypatch.setattr(
            OpenAI_Chat, "__init__", lambda self, client=None, config=None: None
        )
        monkeypatch.setattr(
            base,
            "create_ai_client",
            lambda provider=None: (object(), {"model": "test"}, "openai"),
        )

        return EnhancedAIVanna()

    def test_run_sql_result_returns_formatted_display_and_raw_frame(
        self, enhanced_vanna, monkeypatch
    ):
        raw = pd.DataFrame(
            {
                "Producto": ["CEMENTO"],
                "Facturacion_Total": [4993131],
                "Unidades_Vendidas": [149835],
            }
        )

        monkeypatch.setattr(
            enhanced_vanna.__class__.__bases__[0],
            "run_sql",
            lambda self, sql, **kwargs: raw,
        )

        result = enhanced_vanna.run_sql_result("SELECT 1")
        assert "$4.993.131" in result.display.iloc[0]["Facturacion_Total"]
        assert result.raw.iloc[0]["Facturacion_Total"] == 4993131
        assert enhanced_vanna.run_sql("SELECT 1").iloc[0]["Facturacion_Total"] == (
            "$4.993.131"
        )
        assert not hasattr(enhanced_vanna, "_last_result_df")
        assert not hasattr(enhanced_vanna, "_last_question")

    def test_should_generate_chart_uses_numeric_frame(self, enhanced_vanna):
        raw = pd.DataFrame({"Producto": ["A", "B"], "Facturacion_Total": [1000, 2000]})
        formatted = format_dataframe(raw)
        assert enhanced_vanna.should_generate_chart(raw) is True
        assert enhanced_vanna.should_generate_chart(formatted) is False

    def test_generate_summary_uses_passed_dataframe_not_shared_state(
        self, enhanced_vanna
    ):
        df = pd.DataFrame({"Ventas_Totales": [1000]})
        enhanced_vanna._last_result_df = pd.DataFrame({"Ventas_Totales": [9999]})
        summary = enhanced_vanna.generate_summary("ventas", df)
        assert "1.000" in summary
        assert "9.999" not in summary

    def test_identifier_codes_keep_leading_zeros_in_raw_and_display(
        self, enhanced_vanna
    ):
        raw = pd.DataFrame(
            {
                "clave": ["0030050039"],
                "valor": ["120.50"],
                "ArticulosCodigo": ["00042"],
            }
        )
        normalized = _normalize_chart_dtypes(raw.copy())
        assert normalized.iloc[0]["clave"] == "0030050039"
        assert normalized.iloc[0]["ArticulosCodigo"] == "00042"
        assert normalized.iloc[0]["valor"] == 120.5

        display = format_dataframe(raw.copy())
        assert display.iloc[0]["clave"] == "0030050039"
        assert display.iloc[0]["ArticulosCodigo"] == "00042"

        coerced = coerce_chart_dataframe(display)
        assert coerced.iloc[0]["clave"] == "0030050039"
        assert coerced.iloc[0]["ArticulosCodigo"] == "00042"
