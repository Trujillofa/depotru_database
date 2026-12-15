"""BFF /v1/bi routes: scope gates, read-only NL, mocked report runners."""

from __future__ import annotations

import re

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from depotru_kernel.documents import CANONICAL_EXCLUDED_DOCUMENT_CODES


@pytest.fixture
def bff_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv(
        "PLATFORM_API_KEYS",
        "saleskey:sales,bikey:bi,adminkey:admin,pub:public,b2bkey:b2b",
    )
    from apps.api.bff import create_app

    return TestClient(create_app())


_SYNTH_BANCO = pd.DataFrame(
    [
        {"DocumentosCodigo": "XY", "TotalMasIva": 10, "ano": 2026},
        {"DocumentosCodigo": "AS", "TotalMasIva": 20, "ano": 2026},
        {"DocumentosCodigo": "FV", "TotalMasIva": 30, "ano": 2026},
        {"DocumentosCodigo": "FE", "TotalMasIva": 40, "ano": 2026},
        {"DocumentosCodigo": "FE", "TotalMasIva": 50, "ano": 2025},
    ]
)


def _simulate_wrapped_banco_rows(
    prepared_sql: str, source: pd.DataFrame
) -> pd.DataFrame:
    """Apply source-wrap exclusion then simple outer DocumentosCodigo filters."""
    from business_analyzer.ai import bi_api

    assert bi_api.verify_canonical_document_exclusions(prepared_sql)
    excluded = {c.upper() for c in CANONICAL_EXCLUDED_DOCUMENT_CODES}
    df = source[
        ~source["DocumentosCodigo"].astype(str).str.upper().isin(excluded)
    ].copy()

    # Preserve business NOT IN / <> filters that were not clobbered.
    for match in re.finditer(
        r"DocumentosCodigo\s+NOT\s+IN\s*\(([^)]*)\)",
        prepared_sql,
        flags=re.IGNORECASE,
    ):
        codes = {
            p.strip().strip("'\"").upper()
            for p in match.group(1).split(",")
            if p.strip().strip("'\"")
        }
        # Skip the canonical wrap list itself (already applied at source).
        if codes == excluded:
            continue
        df = df[~df["DocumentosCodigo"].astype(str).str.upper().isin(codes)]

    for match in re.finditer(
        r"DocumentosCodigo\s*(?:<>|!=)\s*'([^']+)'",
        prepared_sql,
        flags=re.IGNORECASE,
    ):
        code = match.group(1).upper()
        df = df[df["DocumentosCodigo"].astype(str).str.upper() != code]

    return df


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
def test_bi_ask_never_runs_when_verification_fails(monkeypatch):
    from business_analyzer.ai import bi_api

    class StubVn:
        def generate_sql(self, question, allow_llm_to_see_data=False):
            return "SELECT * FROM banco_datos"

        def run_sql(self, sql=None, **kwargs):
            raise AssertionError("must not run after failed exclusion")

    monkeypatch.setattr(
        bi_api,
        "apply_canonical_document_exclusion",
        lambda sql: sql,  # leave naked banco_datos — verify must fail closed
    )
    out = bi_api.ask_nl("ventas incompletas", vn=StubVn())
    assert out["ok"] is False
    assert "exclu" in out["error"].lower() or "document" in out["error"].lower()


@pytest.mark.unit
def test_verifier_rejects_where_only_exclusion_without_source_wrap():
    """A WHERE NOT IN list alone must not pass — OR can still leak XY."""
    from business_analyzer.ai import bi_api

    leaky = (
        "SELECT * FROM banco_datos "
        "WHERE DocumentosCodigo NOT IN ('XY','AS','TS','YX','ISC') "
        "OR TotalMasIva > 0"
    )
    assert bi_api.verify_canonical_document_exclusions(leaky) is False
    prepared = bi_api.prepare_ask_sql(leaky)
    assert bi_api.verify_canonical_document_exclusions(prepared) is True


@pytest.mark.unit
def test_or_predicate_cannot_leak_excluded_codes_on_rows():
    """OR must not return XY after repair — assert returned rows, not SQL text."""
    from business_analyzer.ai import bi_api

    raw = (
        "SELECT DocumentosCodigo, TotalMasIva FROM banco_datos "
        "WHERE DocumentosCodigo = 'XY' OR TotalMasIva > 0"
    )
    prepared = bi_api.prepare_ask_sql(raw)
    rows = _simulate_wrapped_banco_rows(prepared, _SYNTH_BANCO)
    codes = set(rows["DocumentosCodigo"].astype(str).str.upper())
    assert "XY" not in codes
    assert "AS" not in codes
    assert "FE" in codes
    assert "FV" in codes


@pytest.mark.unit
def test_business_fv_filter_preserved_on_rows():
    """Repair must not clobber DocumentosCodigo NOT IN ('FV'); FV stays out."""
    from business_analyzer.ai import bi_api

    raw = (
        "SELECT DocumentosCodigo, TotalMasIva FROM banco_datos "
        "WHERE DocumentosCodigo NOT IN ('FV') AND ano = 2026"
    )
    prepared = bi_api.prepare_ask_sql(raw)
    assert "NOT IN ('FV')" in prepared or 'NOT IN ("FV")' in prepared
    # Canonical wrap present without replacing the FV predicate.
    assert "AS banco_datos" in prepared or "AS bd" in prepared.lower()
    for code in CANONICAL_EXCLUDED_DOCUMENT_CODES:
        assert f"'{code}'" in prepared

    rows = _simulate_wrapped_banco_rows(prepared, _SYNTH_BANCO)
    codes = set(rows["DocumentosCodigo"].astype(str).str.upper())
    assert "FV" not in codes
    assert "XY" not in codes
    assert "FE" in codes


@pytest.mark.unit
def test_ask_nl_or_and_fv_return_filtered_rows(monkeypatch):
    from business_analyzer.ai import bi_api

    class OrVn:
        def generate_sql(self, question, allow_llm_to_see_data=False):
            return (
                "SELECT DocumentosCodigo, TotalMasIva FROM banco_datos "
                "WHERE DocumentosCodigo = 'XY' OR TotalMasIva >= 30"
            )

        def run_sql(self, sql=None, **kwargs):
            raise AssertionError("routed via _run_ask_sql mock")

    class FvVn:
        def generate_sql(self, question, allow_llm_to_see_data=False):
            return (
                "SELECT DocumentosCodigo, TotalMasIva FROM banco_datos "
                "WHERE DocumentosCodigo NOT IN ('FV')"
            )

        def run_sql(self, sql=None, **kwargs):
            raise AssertionError("routed via _run_ask_sql mock")

    def _run(_engine, sql):
        return _simulate_wrapped_banco_rows(sql, _SYNTH_BANCO)

    monkeypatch.setattr(bi_api, "_run_ask_sql", _run)

    or_out = bi_api.ask_nl("ventas or", vn=OrVn())
    assert or_out["ok"] is True
    or_codes = {r["DocumentosCodigo"] for r in or_out["rows"]}
    assert "XY" not in or_codes

    fv_out = bi_api.ask_nl("sin fv", vn=FvVn())
    assert fv_out["ok"] is True
    fv_codes = {r["DocumentosCodigo"] for r in fv_out["rows"]}
    assert "FV" not in fv_codes
    assert "XY" not in fv_codes
    assert "FE" in fv_codes


@pytest.mark.unit
def test_document_exclusions_hold_on_joins_and_nested():
    from business_analyzer.ai import bi_api

    join_sql = """
    SELECT bd.TotalMasIva, pa.producto_codigo
    FROM banco_datos bd
    LEFT JOIN productos_adicional pa
      ON bd.ArticulosCodigo = pa.producto_codigo
    """.strip()
    nested_sql = """
    SELECT Marca, SUM(TotalMasIva) AS Ventas
    FROM (
      SELECT marca AS Marca, TotalMasIva
      FROM banco_datos
      WHERE ano = 2026
    ) t
    GROUP BY Marca
    ORDER BY Ventas DESC
    """.strip()
    three_code = (
        "SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS')"
    )

    for raw in (join_sql, nested_sql, three_code):
        prepared = bi_api.prepare_ask_sql(raw)
        assert bi_api.verify_canonical_document_exclusions(prepared)
        for code in CANONICAL_EXCLUDED_DOCUMENT_CODES:
            assert f"'{code}'" in prepared
        assert "SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN" in prepared

    with_year = bi_api.prepare_ask_sql(nested_sql)
    assert "ano = 2026" in with_year


@pytest.mark.unit
def test_non_document_sql_skips_exclusion_gate():
    from business_analyzer.ai import bi_api

    sql = "SELECT TOP 5 name FROM sys.tables"
    assert bi_api.prepare_ask_sql(sql) == sql
    assert bi_api.verify_canonical_document_exclusions(sql) is True


@pytest.mark.unit
def test_bi_ask_applies_exclusions_then_runs(monkeypatch):
    from business_analyzer.ai import bi_api

    executed: list[str] = []

    class FakeVn:
        def generate_sql(self, question, allow_llm_to_see_data=False):
            return "SELECT SUM(TotalMasIva) AS v FROM banco_datos WHERE ano = 2025"

        def run_sql(self, sql=None, **kwargs):
            executed.append(sql or kwargs.get("sql") or "")
            return pd.DataFrame([{"v": 1}])

    monkeypatch.setattr(bi_api, "_run_ask_sql", lambda engine, sql: engine.run_sql(sql))
    out = bi_api.ask_nl("ventas 2025", vn=FakeVn())
    assert out["ok"] is True
    assert len(executed) == 1
    for code in CANONICAL_EXCLUDED_DOCUMENT_CODES:
        assert f"'{code}'" in executed[0]
    assert "ano = 2025" in executed[0]
    assert bi_api.verify_canonical_document_exclusions(executed[0])


@pytest.mark.unit
def test_ask_timeout_and_readonly_isolation(monkeypatch):
    from business_analyzer.ai import bi_api

    monkeypatch.setenv("BI_ASK_QUERY_TIMEOUT", "12")
    monkeypatch.setenv("BI_ASK_READONLY", "0")  # cannot disable app-level gate
    assert bi_api.ask_query_timeout_seconds() == 12
    assert bi_api.bi_ask_readonly_enforced() is True

    capped = bi_api.inject_select_top("SELECT a FROM t", 25)
    assert capped.upper().startswith("SELECT TOP 25")

    distinct = bi_api.inject_select_top("SELECT DISTINCT marca FROM banco_datos", 10)
    assert re.match(r"(?is)^SELECT DISTINCT TOP 10\b", distinct)

    # Existing large TOP / CTE must not bypass the cap.
    rewritten = bi_api.inject_select_top("SELECT TOP 5000 a FROM t", 25)
    assert "TOP 5000" not in rewritten.upper()
    assert re.match(r"(?is)^SELECT TOP 25\b", rewritten)

    cte = bi_api.inject_select_top(
        "WITH x AS (SELECT a FROM t) SELECT a FROM x",
        15,
    )
    assert re.search(r"(?is)\)\s*SELECT TOP 15\b", cte)
    assert not re.search(r"(?is)WITH x AS \(SELECT TOP", cte)


@pytest.mark.unit
def test_bi_recommended_requires_bi_scope(bff_client: TestClient, monkeypatch):
    from business_analyzer.ai import bi_api

    monkeypatch.setattr(
        bi_api, "list_recommended_reports", lambda: {"items": [{"id": "kpi"}]}
    )
    denied = bff_client.get("/v1/bi/reports/recommended", headers={"X-API-Key": "pub"})
    assert denied.status_code == 403

    # Dedicated BI audience (target). Sales still works during Inbox migration.
    ok = bff_client.get("/v1/bi/reports/recommended", headers={"X-API-Key": "bikey"})
    assert ok.status_code == 200
    assert ok.json()["audience"] == "bi"
    assert ok.json()["reports"]["items"][0]["id"] == "kpi"

    sales = bff_client.get(
        "/v1/bi/reports/recommended", headers={"X-API-Key": "saleskey"}
    )
    assert sales.status_code == 200
    assert sales.json()["audience"] == "sales"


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
        headers={"X-API-Key": "bikey"},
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
        headers={"X-API-Key": "bikey"},
    )
    assert resp.status_code == 200
    assert resp.json()["result"]["ok"] is True


@pytest.mark.unit
def test_openapi_includes_bi_paths(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLATFORM_API_KEYS", "saleskey:sales,bikey:bi,b2bkey:b2b")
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
