"""BFF /v1/bi routes: scope gates, read-only NL, mocked report runners."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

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
    # Accept both ``NOT IN (...)`` and sqlglot ``NOT col IN (...)``.
    for match in re.finditer(
        r"(?:DocumentosCodigo\s+NOT\s+IN\s*\(([^)]*)\)|"
        r"NOT\s+DocumentosCodigo\s+IN\s*\(([^)]*)\))",
        prepared_sql,
        flags=re.IGNORECASE,
    ):
        inner = match.group(1) if match.group(1) is not None else match.group(2)
        if re.search(r"\bselect\b", inner or "", flags=re.IGNORECASE):
            # Subquery business exclusion — handled by dedicated exec tests.
            continue
        codes = {
            p.strip().strip("'\"").upper()
            for p in (inner or "").split(",")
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


def _seed_synth_banco_sqlite() -> sqlite3.Connection:
    """In-memory banco_datos fixture for executing transformed SQL."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE banco_datos ("
        "DocumentosCodigo TEXT, TotalMasIva INT, ano INT, x INT, "
        "ArticulosCodigo TEXT)"
    )
    conn.execute("CREATE TABLE productos_adicional (producto_codigo TEXT, x INT)")
    conn.executemany(
        "INSERT INTO banco_datos VALUES (?, ?, ?, ?, ?)",
        [
            ("XY", 10, 2026, 1, "A1"),
            ("AS", 20, 2026, 1, "A1"),
            ("TS", 21, 2026, 1, "A1"),
            ("YX", 22, 2026, 1, "A1"),
            ("ISC", 23, 2026, 1, "A1"),
            ("FV", 30, 2026, 1, "A1"),
            ("FE", 40, 2026, 1, "A1"),
            ("FE", 50, 2025, 1, "A1"),
        ],
    )
    conn.execute("INSERT INTO productos_adicional VALUES ('A1', 1)")
    conn.commit()
    return conn


def _exec_sql_codes(conn: sqlite3.Connection, sql: str) -> set[str]:
    rows = conn.execute(sql).fetchall()
    return {str(r["DocumentosCodigo"]).upper() for r in rows}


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
    out = bi_api.ask_nl("Ventas sin IVA en noviembre 2026", vn=StubVn())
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

    or_out = bi_api.ask_nl("Ventas sin IVA en noviembre 2026", vn=OrVn())
    assert or_out["ok"] is True
    or_codes = {r["DocumentosCodigo"] for r in or_out["rows"]}
    assert "XY" not in or_codes

    fv_out = bi_api.ask_nl("Ventas sin IVA en noviembre 2026", vn=FvVn())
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
    out = bi_api.ask_nl("Ventas sin IVA en noviembre 2026", vn=FakeVn())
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

    # Smaller requested TOP must be preserved (min(requested, cap)).
    preserved = bi_api.inject_select_top("SELECT TOP 1 a FROM t", 100)
    assert re.match(r"(?is)^SELECT TOP 1\b", preserved)
    assert "TOP 100" not in preserved.upper()
    preserved_paren = bi_api.inject_select_top("SELECT TOP (1) a FROM t", 100)
    assert re.match(r"(?is)^SELECT TOP 1\b", preserved_paren)
    preserved_distinct = bi_api.inject_select_top(
        "SELECT DISTINCT TOP 1 marca FROM t", 100
    )
    assert re.match(r"(?is)^SELECT DISTINCT TOP 1\b", preserved_distinct)

    cte = bi_api.inject_select_top(
        "WITH x AS (SELECT a FROM t) SELECT a FROM x",
        15,
    )
    assert re.search(r"(?is)\)\s*SELECT TOP 15\b", cte)
    assert not re.search(r"(?is)WITH x AS \(SELECT TOP", cte)


@pytest.mark.unit
def test_comma_table_list_excludes_xy_preserves_fv_on_rows():
    """Comma FROM lists must wrap every banco_datos ref; assert returned rows."""
    from business_analyzer.ai import bi_api

    # Historical leak: first FROM wrapped, trailing `, banco_datos` accepted bare.
    leaky = (
        "SELECT DocumentosCodigo, TotalMasIva "
        "FROM banco_datos a, productos_adicional b, banco_datos c "
        "WHERE a.DocumentosCodigo NOT IN ('FV')"
    )
    prepared = bi_api.prepare_ask_sql(leaky)
    assert bi_api.verify_canonical_document_exclusions(prepared)
    # Both source refs wrapped (two filtered subqueries).
    assert (
        prepared.lower().count(
            "select * from banco_datos where documentoscodigo not in"
        )
        == 2
    )
    assert "NOT IN ('FV')" in prepared or 'NOT IN ("FV")' in prepared

    rows = _simulate_wrapped_banco_rows(prepared, _SYNTH_BANCO)
    codes = set(rows["DocumentosCodigo"].astype(str).str.upper())
    assert "XY" not in codes
    assert "AS" not in codes
    assert "FV" not in codes  # business filter preserved
    assert "FE" in codes

    # Leading non-document table then comma banco_datos.
    trailing = (
        "SELECT DocumentosCodigo, TotalMasIva "
        "FROM productos_adicional pa, banco_datos bd "
        "WHERE bd.DocumentosCodigo NOT IN ('FV')"
    )
    prepared_trailing = bi_api.prepare_ask_sql(trailing)
    assert bi_api.verify_canonical_document_exclusions(prepared_trailing)
    rows_t = _simulate_wrapped_banco_rows(prepared_trailing, _SYNTH_BANCO)
    codes_t = set(rows_t["DocumentosCodigo"].astype(str).str.upper())
    assert "XY" not in codes_t
    assert "FV" not in codes_t
    assert "FE" in codes_t


@pytest.mark.unit
def test_run_ask_sql_requires_readonly_no_legacy_fallback():
    from business_analyzer.ai import bi_api

    class LegacyOnlyEngine:
        def run_sql(self, sql=None, **kwargs):
            raise AssertionError("legacy run_sql must not be used")

    with pytest.raises(RuntimeError, match="execute_readonly_query"):
        bi_api._run_ask_sql(LegacyOnlyEngine(), "SELECT 1 AS n")


@pytest.mark.unit
def test_full_init_execution_uses_readonly_preserves_fv(monkeypatch):
    """Init → ask_nl execution must call execute_readonly_query, not run_sql."""
    import sys
    import types

    from business_analyzer.ai import bi_api

    bi_api.set_vanna_factory(None)
    readonly_sql: list[str] = []

    class MockDB:
        def execute_readonly_query(self, sql, timeout=None):
            readonly_sql.append(sql)
            # Simulate DB applying the wrapped exclusion + preserved FV filter.
            return _simulate_wrapped_banco_rows(sql, _SYNTH_BANCO).to_dict(
                orient="records"
            )

        def execute_query(self, sql):
            raise AssertionError("execute_query must not be used on ask path")

    class FakeEnhanced:
        def __init__(self):
            self.run_sql_is_set = False
            self.db = None
            self._db = None

        def _ensure_project_run_sql(self):
            # Legacy bind path historically used without attaching db — ask must
            # still require engine.db.execute_readonly_query after _get_vanna.
            self.run_sql_is_set = True

        def generate_sql(self, question, allow_llm_to_see_data=False):
            return (
                "SELECT DocumentosCodigo, TotalMasIva FROM banco_datos "
                "WHERE DocumentosCodigo NOT IN ('FV')"
            )

        def run_sql(self, sql=None, **kwargs):
            raise AssertionError("legacy run_sql must not be used")

    mock_db = MockDB()
    fake_mod = types.ModuleType("vanna_grok")
    fake_mod.EnhancedAIVanna = FakeEnhanced
    monkeypatch.setitem(sys.modules, "vanna_grok", fake_mod)
    monkeypatch.setattr(
        "business_analyzer.core.db_factory.get_database",
        lambda reuse=True: mock_db,
    )

    try:
        out = bi_api.ask_nl("Ventas sin IVA en noviembre 2026")
        engine = bi_api._get_vanna()
        assert engine.db is mock_db
        assert engine._db is mock_db
    finally:
        bi_api.set_vanna_factory(None)

    assert out["ok"] is True
    assert len(readonly_sql) == 1
    executed = readonly_sql[0]
    assert "NOT IN ('FV')" in executed or 'NOT IN ("FV")' in executed
    for code in CANONICAL_EXCLUDED_DOCUMENT_CODES:
        assert f"'{code}'" in executed
    assert bi_api.verify_canonical_document_exclusions(executed)

    codes = {r["DocumentosCodigo"] for r in out["rows"]}
    assert "XY" not in codes
    assert "FV" not in codes
    assert "FE" in codes


@pytest.mark.unit
def test_vanna_ensure_document_exclusion_preserves_fv_on_exec():
    """Vanna repair source-wraps; business FV filter stays and executes correctly."""
    from business_analyzer.ai.vanna import AIVanna

    raw = (
        "SELECT DocumentosCodigo, TotalMasIva FROM banco_datos "
        "WHERE DocumentosCodigo NOT IN ('FV') AND ano = 2026"
    )
    repaired = AIVanna._ensure_document_exclusion(raw)
    assert "'FV'" in repaired
    for code in CANONICAL_EXCLUDED_DOCUMENT_CODES:
        assert f"'{code}'" in repaired
    # Business literal list preserved (not replaced by canonical-only).
    assert re.search(
        r"DocumentosCodigo\s+NOT\s+IN\s*\(\s*'FV'\s*\)",
        repaired,
        flags=re.I,
    )

    conn = _seed_synth_banco_sqlite()
    try:
        codes = _exec_sql_codes(conn, repaired)
    finally:
        conn.close()
    assert "FV" not in codes
    assert "XY" not in codes
    assert "AS" not in codes
    assert "TS" not in codes
    assert "YX" not in codes
    assert "ISC" not in codes
    assert "FE" in codes

    ne_raw = (
        "SELECT DocumentosCodigo, TotalMasIva FROM banco_datos "
        "WHERE DocumentosCodigo <> 'FV'"
    )
    ne_repaired = AIVanna._ensure_document_exclusion(ne_raw)
    assert "<> 'FV'" in ne_repaired or "<>'FV'" in ne_repaired.replace(" ", "")
    for code in CANONICAL_EXCLUDED_DOCUMENT_CODES:
        assert f"'{code}'" in ne_repaired
    conn = _seed_synth_banco_sqlite()
    try:
        ne_codes = _exec_sql_codes(conn, ne_repaired)
    finally:
        conn.close()
    assert "FV" not in ne_codes
    assert "XY" not in ne_codes
    assert "FE" in ne_codes


@pytest.mark.unit
def test_subquery_not_in_business_exclusion_preserved_on_exec():
    """``NOT IN (SELECT ...)`` must stay a subquery; FV still filtered, XY out."""
    from business_analyzer.ai import bi_api
    from business_analyzer.ai.vanna import AIVanna

    raw = (
        "SELECT DocumentosCodigo, TotalMasIva FROM banco_datos "
        "WHERE DocumentosCodigo NOT IN (SELECT code FROM excluded_business) "
        "AND ano = 2026"
    )
    prepared = bi_api.prepare_ask_sql(raw)
    assert re.search(
        r"DocumentosCodigo\s+NOT\s+IN\s*\(\s*SELECT\b",
        prepared,
        flags=re.IGNORECASE,
    )
    # Must not quote the subquery into a fake literal code list.
    assert "'SELECT" not in prepared.upper().replace(" ", "")
    assert bi_api.verify_canonical_document_exclusions(prepared)

    repaired = AIVanna._ensure_document_exclusion(raw)
    assert re.search(
        r"DocumentosCodigo\s+NOT\s+IN\s*\(\s*SELECT\b",
        repaired,
        flags=re.IGNORECASE,
    )

    conn = _seed_synth_banco_sqlite()
    try:
        conn.execute("CREATE TABLE excluded_business (code TEXT)")
        conn.execute("INSERT INTO excluded_business VALUES ('FV')")
        conn.commit()
        codes = _exec_sql_codes(conn, prepared)
        vanna_codes = _exec_sql_codes(conn, repaired)
    finally:
        conn.close()

    for result in (codes, vanna_codes):
        assert "FV" not in result  # business subquery exclusion
        assert "XY" not in result
        assert "AS" not in result
        assert "FE" in result


@pytest.mark.unit
def test_commented_join_does_not_leak_xy_or_false_pass():
    """Commented JOIN must not confuse pairing; real source stays filtered."""
    from business_analyzer.ai import bi_api

    raw = """
    SELECT a.DocumentosCodigo AS DocumentosCodigo, a.TotalMasIva
    FROM banco_datos a
    -- JOIN banco_datos b ON a.x = b.x
    WHERE a.ano = 2026
    """.strip()
    prepared = bi_api.prepare_ask_sql(raw)
    assert bi_api.verify_canonical_document_exclusions(prepared)
    # Comment text must not be rewritten into a second source wrap.
    assert (
        prepared.count("SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN") == 1
    )

    conn = _seed_synth_banco_sqlite()
    try:
        codes = _exec_sql_codes(conn, prepared)
    finally:
        conn.close()
    assert "XY" not in codes
    assert "FE" in codes

    block = """
    SELECT DocumentosCodigo, TotalMasIva FROM banco_datos
    /* JOIN banco_datos b ON 1=1 */
    WHERE ano = 2026
    """.strip()
    prepared_block = bi_api.prepare_ask_sql(block)
    assert bi_api.verify_canonical_document_exclusions(prepared_block)
    conn = _seed_synth_banco_sqlite()
    try:
        assert "XY" not in _exec_sql_codes(conn, prepared_block)
    finally:
        conn.close()


@pytest.mark.unit
def test_db_qualified_and_unsupported_banco_fail_closed():
    """Database-qualified / ambiguous banco_datos shapes must fail closed."""
    from business_analyzer.ai import bi_api
    from business_analyzer.ai.vanna import AIVanna

    for raw in (
        "SELECT * FROM dbo.banco_datos WHERE ano = 2026",
        "SELECT * FROM SmartBusiness.dbo.banco_datos WHERE ano = 2026",
        "SELECT * FROM [SmartBusiness].[dbo].[banco_datos]",
    ):
        applied = bi_api.apply_canonical_document_exclusion(raw)
        assert bi_api.verify_canonical_document_exclusions(applied) is False
        with pytest.raises(bi_api.DocumentExclusionError):
            bi_api.prepare_ask_sql(raw)
        with pytest.raises(bi_api.DocumentExclusionError):
            AIVanna._ensure_document_exclusion(raw)


@pytest.mark.unit
def test_mixed_quoted_banco_refs_exclude_xy_on_exec():
    """Quoted + unquoted table sources must all wrap; XY must not leak."""
    from business_analyzer.ai import bi_api

    mixed = (
        "SELECT a.DocumentosCodigo AS DocumentosCodigo, a.TotalMasIva "
        'FROM banco_datos a JOIN "banco_datos" b ON a.x = b.x '
        "WHERE a.ano = 2026"
    )
    bracketed = (
        "SELECT DocumentosCodigo, TotalMasIva " "FROM [banco_datos] " "WHERE ano = 2026"
    )
    conn = _seed_synth_banco_sqlite()
    try:
        for raw in (mixed, bracketed):
            prepared = bi_api.prepare_ask_sql(raw)
            assert bi_api.verify_canonical_document_exclusions(prepared)
            codes = _exec_sql_codes(conn, prepared)
            assert "XY" not in codes
            assert "AS" not in codes
            assert "FE" in codes
            assert "FV" in codes
    finally:
        conn.close()


@pytest.mark.unit
def test_select_list_banco_column_not_rewritten_as_table():
    """``banco_datos.Column`` in SELECT must not become a subquery wrap."""
    from business_analyzer.ai import bi_api

    select_only = "SELECT a.x, banco_datos.DocumentosCodigo FROM productos_adicional a"
    applied = bi_api.apply_canonical_document_exclusion(select_only)
    assert "AS banco_datos.DocumentosCodigo" not in applied
    assert applied == select_only
    with pytest.raises(bi_api.DocumentExclusionError):
        bi_api.prepare_ask_sql(select_only)

    # Real table source still wraps; SELECT qualifier left intact.
    with_from = (
        "SELECT TOP 5 banco_datos.TotalMasIva AS TotalMasIva, "
        "banco_datos.DocumentosCodigo AS DocumentosCodigo "
        "FROM productos_adicional pa, banco_datos "
        "WHERE banco_datos.ano = 2026"
    )
    prepared = bi_api.prepare_ask_sql(with_from)
    assert "AS banco_datos.TotalMasIva" not in prepared
    assert "AS banco_datos.DocumentosCodigo" not in prepared
    assert bi_api.verify_canonical_document_exclusions(prepared)

    conn = _seed_synth_banco_sqlite()
    try:
        # SQLite has no TOP — normalize for execution while keeping wrap semantics.
        exec_sql = re.sub(r"(?i)^SELECT\s+TOP\s+\d+\s+", "SELECT ", prepared, count=1)
        codes = _exec_sql_codes(conn, exec_sql)
    finally:
        conn.close()
    assert "XY" not in codes
    assert "FE" in codes


@pytest.mark.unit
def test_canonical_literal_verification_direct_and_business_ok():
    """Five direct literals (alone or with business AND) are source-safe."""
    from business_analyzer.ai import bi_api
    from depotru_kernel.documents import excluded_document_sql_in_list

    codes = excluded_document_sql_in_list()
    five = (
        f"SELECT DocumentosCodigo, TotalMasIva FROM "
        f"(SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN ({codes})) AS b"
    )
    five_biz = (
        f"SELECT DocumentosCodigo, TotalMasIva FROM "
        f"(SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN ({codes}) "
        f"AND ano = 2026) AS b"
    )
    for sql in (five, five_biz):
        assert bi_api.verify_canonical_document_exclusions(sql) is True
        prepared = bi_api.prepare_ask_sql(sql)
        assert bi_api.verify_canonical_document_exclusions(prepared) is True
        rows = _simulate_wrapped_banco_rows(prepared, _SYNTH_BANCO)
        codes_out = set(rows["DocumentosCodigo"].astype(str).str.upper())
        assert "XY" not in codes_out
        assert "FE" in codes_out


@pytest.mark.unit
def test_canonical_literal_verification_rejects_untrusted_shapes():
    """Missing codes, functions, nested exprs, OR, lowercase → not source-safe."""
    from business_analyzer.ai import bi_api
    from depotru_kernel.documents import excluded_document_sql_in_list

    codes = excluded_document_sql_in_list()
    cases = {
        "missing": (
            "SELECT * FROM (SELECT * FROM banco_datos WHERE DocumentosCodigo "
            "NOT IN ('XY','AS','TS','YX')) AS b"
        ),
        "function": (
            "SELECT * FROM (SELECT * FROM banco_datos WHERE DocumentosCodigo "
            "NOT IN (UPPER('XY'),'AS','TS','YX','ISC')) AS b"
        ),
        "nested": (
            "SELECT * FROM (SELECT * FROM banco_datos WHERE DocumentosCodigo "
            "NOT IN (('XY'),'AS','TS','YX','ISC')) AS b"
        ),
        "or_under": (
            f"SELECT * FROM (SELECT * FROM banco_datos WHERE DocumentosCodigo "
            f"NOT IN ({codes}) OR 1=1) AS b"
        ),
        "lowercase": (
            "SELECT * FROM (SELECT * FROM banco_datos WHERE DocumentosCodigo "
            "NOT IN ('xy','as','ts','yx','isc')) AS b"
        ),
    }
    for name, raw in cases.items():
        assert bi_api.verify_canonical_document_exclusions(raw) is False, name
        prepared = bi_api.prepare_ask_sql(raw)
        assert bi_api.verify_canonical_document_exclusions(prepared) is True, name
        # Business / untrusted predicate text preserved; independent wrap added.
        assert "SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN" in prepared
        for code in CANONICAL_EXCLUDED_DOCUMENT_CODES:
            assert f"'{code}'" in prepared
        rows = _simulate_wrapped_banco_rows(prepared, _SYNTH_BANCO)
        codes_out = set(rows["DocumentosCodigo"].astype(str).str.upper())
        assert "XY" not in codes_out, name
        assert "FE" in codes_out, name


@pytest.mark.unit
def test_subquery_exclusion_plus_independent_canonical_on_rows():
    """Dynamic subquery NOT IN stays; independent canonical wrap excludes XY."""
    from business_analyzer.ai import bi_api

    raw = (
        "SELECT DocumentosCodigo, TotalMasIva FROM banco_datos "
        "WHERE DocumentosCodigo NOT IN (SELECT code FROM excluded_business)"
    )
    prepared = bi_api.prepare_ask_sql(raw)
    assert re.search(
        r"DocumentosCodigo\s+NOT\s+IN\s*\(\s*SELECT\b",
        prepared,
        flags=re.IGNORECASE,
    )
    assert bi_api.verify_canonical_document_exclusions(prepared) is True

    conn = _seed_synth_banco_sqlite()
    try:
        conn.execute("CREATE TABLE excluded_business (code TEXT)")
        conn.execute("INSERT INTO excluded_business VALUES ('FV')")
        conn.commit()
        codes = _exec_sql_codes(conn, prepared)
    finally:
        conn.close()
    assert "FV" not in codes
    assert "XY" not in codes
    assert "FE" in codes


@pytest.mark.unit
def test_already_wrapped_no_extra_wrap_and_repair_idempotent():
    from business_analyzer.ai import bi_api
    from depotru_kernel.documents import excluded_document_sql_in_list

    codes = excluded_document_sql_in_list()
    wrapped = (
        f"SELECT DocumentosCodigo FROM "
        f"(SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN ({codes})) AS b"
    )
    once = bi_api.apply_canonical_document_exclusion(wrapped)
    twice = bi_api.apply_canonical_document_exclusion(once)
    assert once == twice == wrapped or (
        bi_api.verify_canonical_document_exclusions(once)
        and once == twice
        and once.count("SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN") == 1
    )
    prepared = bi_api.prepare_ask_sql(wrapped)
    assert (
        prepared.count("SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN") == 1
    )


@pytest.mark.unit
def test_quoted_table_aliases_preserved_structurally():
    """Bracketed / quoted / reserved aliases must survive wrap without ParseError."""
    from business_analyzer.ai import bi_api

    samples = [
        (
            "SELECT [Sales data].DocumentosCodigo AS DocumentosCodigo, "
            "[Sales data].TotalMasIva AS TotalMasIva "
            "FROM banco_datos AS [Sales data] WHERE [Sales data].ano = 2026",
            "Sales data",
        ),
        (
            "SELECT [Order].DocumentosCodigo AS DocumentosCodigo, "
            "[Order].TotalMasIva AS TotalMasIva "
            "FROM banco_datos AS [Order] WHERE [Order].ano = 2026",
            "Order",
        ),
        (
            "SELECT [Ventas año].DocumentosCodigo AS DocumentosCodigo, "
            "[Ventas año].TotalMasIva AS TotalMasIva "
            "FROM banco_datos AS [Ventas año] WHERE [Ventas año].ano = 2026",
            "Ventas año",
        ),
        (
            'SELECT "Sales data".DocumentosCodigo AS DocumentosCodigo, '
            '"Sales data".TotalMasIva AS TotalMasIva '
            'FROM banco_datos AS "Sales data" WHERE "Sales data".ano = 2026',
            "Sales data",
        ),
        (
            "SELECT b.DocumentosCodigo AS DocumentosCodigo, b.TotalMasIva AS TotalMasIva "
            "FROM banco_datos AS b WHERE b.ano = 2026",
            "b",
        ),
        (
            "SELECT DocumentosCodigo, TotalMasIva FROM banco_datos WHERE ano = 2026",
            "banco_datos",
        ),
    ]

    conn = _seed_synth_banco_sqlite()
    try:
        for raw, alias in samples:
            prepared = bi_api.prepare_ask_sql(raw)
            assert bi_api.verify_canonical_document_exclusions(prepared)
            # Reparse T-SQL and confirm alias survives structurally.
            tree = bi_api._parse_tsql(prepared)
            rendered = bi_api._render_tsql(tree)
            assert bi_api.verify_canonical_document_exclusions(rendered)
            assert alias in prepared or f'"{alias}"' in prepared
            for code in CANONICAL_EXCLUDED_DOCUMENT_CODES:
                assert f"'{code}'" in prepared

            again = bi_api.apply_canonical_document_exclusion(prepared)
            assert bi_api.verify_canonical_document_exclusions(again)
            assert again.count(
                "SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN"
            ) == prepared.count(
                "SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN"
            )

            codes = _exec_sql_codes(conn, prepared)
            assert "XY" not in codes
            assert "FE" in codes
    finally:
        conn.close()

    join_raw = (
        "SELECT [Sales data].DocumentosCodigo AS DocumentosCodigo, "
        "[Order].TotalMasIva AS TotalMasIva "
        "FROM banco_datos AS [Sales data] "
        "JOIN banco_datos AS [Order] "
        "ON [Sales data].ArticulosCodigo = [Order].ArticulosCodigo "
        "WHERE [Sales data].ano = 2026"
    )
    join_prepared = bi_api.prepare_ask_sql(join_raw)
    assert bi_api.verify_canonical_document_exclusions(join_prepared)
    assert (
        join_prepared.count("SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN")
        == 2
    )
    bi_api._parse_tsql(join_prepared)  # reparse T-SQL
    again_join = bi_api.apply_canonical_document_exclusion(join_prepared)
    assert (
        again_join.count("SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN") == 2
    )

    conn = _seed_synth_banco_sqlite()
    try:
        codes = _exec_sql_codes(conn, join_prepared)
    finally:
        conn.close()
    assert "XY" not in codes
    assert "FE" in codes


@pytest.mark.unit
def test_exclusion_predicate_must_belong_to_physical_source():
    """Outer / unrelated DocumentosCodigo refs cannot establish source safety.

    Asserts aggregate counts and returned records — not only verifier booleans.
    Seed: XY/AS/TS/YX/ISC + FV(30) + FE(40@2026) + FE(50@2025) → eligible n=3, Σ=120.
    """
    from business_analyzer.ai import bi_api
    from depotru_kernel.documents import excluded_document_sql_in_list

    codes = excluded_document_sql_in_list()
    eligible_n = 3
    eligible_sum = 120  # 30+40+50

    # --- Ordinary canonical wrap (unqualified, unambiguous) ---
    ordinary = (
        f"SELECT DocumentosCodigo, SUM(TotalMasIva) AS total, COUNT(*) AS cnt "
        f"FROM (SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN ({codes})) AS b "
        f"GROUP BY DocumentosCodigo ORDER BY DocumentosCodigo"
    )
    assert bi_api.verify_canonical_document_exclusions(ordinary) is True
    ordinary_prepared = bi_api.prepare_ask_sql(ordinary)
    assert bi_api.verify_canonical_document_exclusions(ordinary_prepared) is True

    # --- Matching alias on the same physical source ---
    matching = (
        f"SELECT DocumentosCodigo, TotalMasIva, COUNT(*) OVER() AS n FROM ("
        f"SELECT * FROM banco_datos AS b "
        f"WHERE b.DocumentosCodigo NOT IN ({codes})) AS x"
    )
    assert bi_api.verify_canonical_document_exclusions(matching) is True
    matching_prepared = bi_api.prepare_ask_sql(matching)

    # --- Unrelated alias: must not be trusted; independent wrap applied ---
    unrelated = (
        f"SELECT DocumentosCodigo FROM ("
        f"SELECT * FROM banco_datos AS b "
        f"WHERE other.DocumentosCodigo NOT IN ({codes})) AS x"
    )
    assert bi_api.verify_canonical_document_exclusions(unrelated) is False
    unrelated_prepared = bi_api.prepare_ask_sql(unrelated)
    assert bi_api.verify_canonical_document_exclusions(unrelated_prepared) is True
    assert (
        unrelated_prepared.count(
            "SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN"
        )
        >= 1
    )

    # --- Outer reference (bare source, foreign qualifier) ---
    outer_ref = (
        f"SELECT DocumentosCodigo FROM ("
        f"SELECT * FROM banco_datos "
        f"WHERE o.DocumentosCodigo NOT IN ({codes})) AS x"
    )
    assert bi_api.verify_canonical_document_exclusions(outer_ref) is False
    outer_prepared = bi_api.prepare_ask_sql(outer_ref)
    assert bi_api.verify_canonical_document_exclusions(outer_prepared) is True
    assert (
        outer_prepared.count("SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN")
        >= 1
    )

    # --- Correlated scalar subquery: outer alias must not seal the inner source ---
    correlated = f"""
    SELECT a.DocumentosCodigo AS DocumentosCodigo,
      (SELECT SUM(TotalMasIva) FROM (
         SELECT * FROM banco_datos
         WHERE a.DocumentosCodigo NOT IN ({codes})
       ) AS b) AS total,
      (SELECT COUNT(*) FROM (
         SELECT * FROM banco_datos
         WHERE a.DocumentosCodigo NOT IN ({codes})
       ) AS b2) AS cnt
    FROM banco_datos a
    WHERE a.DocumentosCodigo = 'FE' AND a.ano = 2026
    """.strip()
    assert bi_api.verify_canonical_document_exclusions(correlated) is False
    correlated_prepared = bi_api.prepare_ask_sql(correlated)
    assert bi_api.verify_canonical_document_exclusions(correlated_prepared) is True
    # Outer + both scalar inners independently wrapped.
    assert (
        correlated_prepared.count(
            "SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN"
        )
        >= 3
    )

    # --- Correlated with mismatched inner alias (z vs b) ---
    mismatched = f"""
    SELECT z.DocumentosCodigo AS DocumentosCodigo,
      (SELECT SUM(TotalMasIva) FROM (
         SELECT * FROM banco_datos AS b
         WHERE z.DocumentosCodigo NOT IN ({codes})
       ) AS s) AS total,
      (SELECT COUNT(*) FROM (
         SELECT * FROM banco_datos AS b
         WHERE z.DocumentosCodigo NOT IN ({codes})
       ) AS s2) AS cnt
    FROM banco_datos z
    WHERE z.DocumentosCodigo = 'FE' AND z.ano = 2026
    """.strip()
    assert bi_api.verify_canonical_document_exclusions(mismatched) is False
    mismatched_prepared = bi_api.prepare_ask_sql(mismatched)
    assert bi_api.verify_canonical_document_exclusions(mismatched_prepared) is True

    conn = _seed_synth_banco_sqlite()
    try:
        ordinary_rows = conn.execute(ordinary_prepared).fetchall()
        ordinary_codes = {str(r["DocumentosCodigo"]).upper() for r in ordinary_rows}
        assert ordinary_codes == {"FE", "FV"}
        assert sum(int(r["total"]) for r in ordinary_rows) == eligible_sum
        assert sum(int(r["cnt"]) for r in ordinary_rows) == eligible_n
        for bad in CANONICAL_EXCLUDED_DOCUMENT_CODES:
            assert bad not in ordinary_codes

        matching_rows = conn.execute(matching_prepared).fetchall()
        matching_codes = {str(r["DocumentosCodigo"]).upper() for r in matching_rows}
        assert "XY" not in matching_codes
        assert "AS" not in matching_codes
        assert "FE" in matching_codes and "FV" in matching_codes
        assert int(matching_rows[0]["n"]) == eligible_n
        assert sum(int(r["TotalMasIva"]) for r in matching_rows) == eligible_sum

        corr_rows = conn.execute(correlated_prepared).fetchall()
        assert len(corr_rows) == 1
        assert str(corr_rows[0]["DocumentosCodigo"]).upper() == "FE"
        assert int(corr_rows[0]["total"]) == eligible_sum
        assert int(corr_rows[0]["cnt"]) == eligible_n

        mis_rows = conn.execute(mismatched_prepared).fetchall()
        assert len(mis_rows) == 1
        assert str(mis_rows[0]["DocumentosCodigo"]).upper() == "FE"
        assert int(mis_rows[0]["total"]) == eligible_sum
        assert int(mis_rows[0]["cnt"]) == eligible_n

        # Business FV exclusion preserved alongside ownership-driven wraps.
        biz = (
            "SELECT DocumentosCodigo, TotalMasIva FROM banco_datos "
            "WHERE DocumentosCodigo NOT IN ('FV')"
        )
        biz_prepared = bi_api.prepare_ask_sql(biz)
        assert "NOT IN ('FV')" in biz_prepared or 'NOT IN ("FV")' in biz_prepared
        biz_codes = _exec_sql_codes(conn, biz_prepared)
        assert "FV" not in biz_codes
        assert "XY" not in biz_codes
        assert "FE" in biz_codes
    finally:
        conn.close()


@pytest.mark.unit
def test_quoted_alias_ownership_exact_identifier_compare():
    """Quoted / reserved / Unicode aliases own predicates only on exact match.

    Ownership compares sqlglot Identifier ``(this, quoted)`` exactly — no
    ``strip`` / ``lower`` / casefold. Matching quoted wraps stay trusted;
    case or quoting mismatches fail closed and get an independent wrap.
    Seed eligible n=3, Σ=120 (FV+FE+FE).
    """
    from business_analyzer.ai import bi_api
    from depotru_kernel.documents import excluded_document_sql_in_list

    codes = excluded_document_sql_in_list()
    eligible_n = 3
    eligible_sum = 120

    matching_quoted = [
        (
            "Sales data",
            f"SELECT DocumentosCodigo, TotalMasIva, COUNT(*) OVER() AS n FROM ("
            f"SELECT * FROM banco_datos AS [Sales data] "
            f"WHERE [Sales data].DocumentosCodigo NOT IN ({codes})) AS x",
        ),
        (
            "Order",
            f"SELECT DocumentosCodigo, TotalMasIva, COUNT(*) OVER() AS n FROM ("
            f"SELECT * FROM banco_datos AS [Order] "
            f"WHERE [Order].DocumentosCodigo NOT IN ({codes})) AS x",
        ),
        (
            "Ventas año",
            f"SELECT DocumentosCodigo, TotalMasIva, COUNT(*) OVER() AS n FROM ("
            f"SELECT * FROM banco_datos AS [Ventas año] "
            f"WHERE [Ventas año].DocumentosCodigo NOT IN ({codes})) AS x",
        ),
        (
            "Sales data",
            f"SELECT DocumentosCodigo, TotalMasIva, COUNT(*) OVER() AS n FROM ("
            f'SELECT * FROM banco_datos AS "Sales data" '
            f'WHERE "Sales data".DocumentosCodigo NOT IN ({codes})) AS x',
        ),
    ]

    # Case mismatch and quoting mismatch must not establish ownership.
    mismatch_cases = [
        (
            f"SELECT DocumentosCodigo FROM ("
            f"SELECT * FROM banco_datos AS B "
            f"WHERE b.DocumentosCodigo NOT IN ({codes})) AS x"
        ),
        (
            f"SELECT DocumentosCodigo FROM ("
            f"SELECT * FROM banco_datos AS b "
            f"WHERE B.DocumentosCodigo NOT IN ({codes})) AS x"
        ),
        (
            f"SELECT DocumentosCodigo FROM ("
            f"SELECT * FROM banco_datos AS [b] "
            f"WHERE b.DocumentosCodigo NOT IN ({codes})) AS x"
        ),
        (
            f"SELECT DocumentosCodigo FROM ("
            f"SELECT * FROM banco_datos AS b "
            f"WHERE [b].DocumentosCodigo NOT IN ({codes})) AS x"
        ),
    ]

    conn = _seed_synth_banco_sqlite()
    try:
        for _alias, sql in matching_quoted:
            assert bi_api.verify_canonical_document_exclusions(sql) is True
            prepared = bi_api.prepare_ask_sql(sql)
            assert bi_api.verify_canonical_document_exclusions(prepared) is True
            # Already-owned wrap: no extra independent wrap injected.
            assert (
                prepared.count(
                    "SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN"
                )
                == 0
            )
            rows = conn.execute(prepared).fetchall()
            got = {str(r["DocumentosCodigo"]).upper() for r in rows}
            assert "XY" not in got and "AS" not in got
            assert "FE" in got and "FV" in got
            assert int(rows[0]["n"]) == eligible_n
            assert sum(int(r["TotalMasIva"]) for r in rows) == eligible_sum

        for sql in mismatch_cases:
            assert bi_api.verify_canonical_document_exclusions(sql) is False
            prepared = bi_api.prepare_ask_sql(sql)
            assert bi_api.verify_canonical_document_exclusions(prepared) is True
            assert (
                prepared.count(
                    "SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN"
                )
                >= 1
            )
            codes_out = _exec_sql_codes(conn, prepared)
            assert "XY" not in codes_out
            assert "FE" in codes_out

        # Ownership helpers must not normalize identifiers.
        import inspect

        owned_src = inspect.getsource(bi_api._documentos_column_owned_by_source)
        key_src = inspect.getsource(bi_api._sqlglot_ident_key)
        qual_src = inspect.getsource(bi_api._banco_source_qualifier_key)
        for src in (owned_src, key_src, qual_src):
            assert ".strip(" not in src
            assert ".lower(" not in src
            assert ".casefold(" not in src
    finally:
        conn.close()


@pytest.mark.unit
def test_bi_recommended_requires_bi_scope(bff_client: TestClient, monkeypatch):
    from business_analyzer.ai import bi_api

    monkeypatch.setattr(
        bi_api, "list_recommended_reports", lambda: {"items": [{"id": "kpi"}]}
    )
    denied = bff_client.get("/v1/bi/reports/recommended", headers={"X-API-Key": "pub"})
    assert denied.status_code == 403

    ok = bff_client.get("/v1/bi/reports/recommended", headers={"X-API-Key": "bikey"})
    assert ok.status_code == 200
    assert ok.json()["audience"] == "bi"
    assert ok.json()["reports"]["items"][0]["id"] == "kpi"

    # The server-side key mapping wins over a caller-supplied audience.
    headers = {"X-API-Key": "saleskey", "X-Audience": "bi"}
    sales = bff_client.get("/v1/bi/reports/recommended", headers=headers)
    assert sales.status_code == 403
    denied_tool = bff_client.post(
        "/v1/tools/call",
        headers=headers,
        json={"name": "bi.customer_orders", "params": {"terceros_id": 1}},
    )
    assert denied_tool.status_code == 403
    catalog = bff_client.get("/v1/tools", headers=headers)
    assert catalog.status_code == 200
    assert catalog.json()["audience"] == "sales"
    names = {tool["name"] for tool in catalog.json()["tools"]}
    assert "catalog.quote_search" in names
    assert not any(name.startswith("bi.") for name in names)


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
    assert "/v1/bi/reports/transport" in paths


@pytest.mark.unit
def test_bi_transport_route_mocked(bff_client: TestClient, monkeypatch):
    from business_analyzer.ai import bi_api

    monkeypatch.setattr(
        bi_api,
        "run_transport_cost_report",
        lambda **kwargs: {
            "type": "transport_cost",
            "status_text": "ok",
            "year": kwargs["year"],
            "month": kwargs["month"],
        },
    )
    resp = bff_client.post(
        "/v1/bi/reports/transport",
        json={"year": 2026, "month": 11},
        headers={"X-API-Key": "bikey"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["audience"] == "bi"
    assert body["result"]["type"] == "transport_cost"
    assert body["result"]["month"] == 11


@pytest.mark.unit
def test_bi_transport_report_composes_payload_and_writes_files(tmp_path, monkeypatch):
    from business_analyzer.ai import bi_api
    from business_analyzer.core.config import Config
    from business_analyzer.reports import transport_cost_report as report_mod

    freight = tmp_path / "freight_cargue_noviembre_2026.xlsx"
    freight.write_bytes(b"placeholder")
    trip = tmp_path / "trip_log_noviembre_2026.csv"
    trip.write_text("Cargue,Dias\nC01,2\n", encoding="utf-8")
    out_dir = tmp_path / "salida"
    monkeypatch.setenv("TRANSPORT_COST_INPUT_DIR", str(tmp_path))
    monkeypatch.delenv("TRANSPORT_COST_FREIGHT_XLSX", raising=False)
    monkeypatch.delenv("TRANSPORT_COST_TRIP_LOG", raising=False)
    monkeypatch.setattr(Config, "ensure_output_dir", classmethod(lambda cls: out_dir))

    calls = {}
    fake_report = {
        "summary": {
            "total_cost_real": 26337626.4,
            "pct_ventas_real": 4.787,
            "pct_ventas_12m": 4.064,
            "cobertura_real_pct": 133.5,
            "total_days": 28.0,
            "days_source_counts": {
                "viajes": 14,
                "archivo": 0,
                "peajes": 0,
                "defecto": 0,
            },
        }
    }

    def fake_build(freight_xlsx, **kwargs):
        calls["freight_xlsx"] = freight_xlsx
        calls.update(kwargs)
        return fake_report

    monkeypatch.setattr(report_mod, "run_transport_cost_report", fake_build)
    monkeypatch.setattr(report_mod, "render_html", lambda _: "<html>ok</html>")
    monkeypatch.setattr(report_mod, "render_markdown", lambda _: "# ok")
    monkeypatch.setattr(
        report_mod,
        "export_xlsx",
        lambda _, path: Path(path).write_bytes(b"xlsx"),
    )

    result = bi_api.run_transport_cost_report(year=2026, month=11)

    assert calls["freight_xlsx"] == freight
    assert calls["trip_log"] == trip
    assert result["type"] == "transport_cost"
    assert result["filename"] == "transport_cost_cargue_noviembre_2026.html"
    assert result["artifact_id"]
    assert result["download_url"] == f"/v1/bi/reports/files/{result['artifact_id']}"
    assert result["files"] == [
        {"format": "html", "filename": "transport_cost_cargue_noviembre_2026.html"},
        {"format": "xlsx", "filename": "transport_cost_cargue_noviembre_2026.xlsx"},
        {"format": "md", "filename": "transport_cost_cargue_noviembre_2026.md"},
    ]
    assert result["summary"]["days_source_counts"]["viajes"] == 14
    assert "4,8%" in result["status_text"]  # formatted status uses Spanish decimal
    assert "4,8%" in result["text"]
    assert (out_dir / "transport_cost_cargue_noviembre_2026.html").read_text(
        encoding="utf-8"
    ) == "<html>ok</html>"
    assert (out_dir / "transport_cost_cargue_noviembre_2026.md").read_text(
        encoding="utf-8"
    ) == "# ok"
    assert (
        out_dir / "transport_cost_cargue_noviembre_2026.xlsx"
    ).read_bytes() == b"xlsx"


@pytest.mark.unit
def test_bi_transport_report_missing_input_and_invalid_format(tmp_path, monkeypatch):
    from business_analyzer.ai import bi_api
    from business_analyzer.core.config import Config

    monkeypatch.setenv("TRANSPORT_COST_INPUT_DIR", str(tmp_path))
    monkeypatch.delenv("TRANSPORT_COST_FREIGHT_XLSX", raising=False)
    monkeypatch.delenv("TRANSPORT_COST_TRIP_LOG", raising=False)
    monkeypatch.setattr(
        Config, "ensure_output_dir", classmethod(lambda cls: tmp_path / "salida")
    )
    missing = bi_api.run_transport_cost_report(year=2026, month=11)
    assert missing["type"] == "error"
    assert "No existe el reporte de flete" in missing["error"]

    bad = bi_api.run_transport_cost_report(year=2026, month=11, fmt="pdf")
    assert bad["type"] == "error"
    assert "Formato no soportado" in bad["error"]
