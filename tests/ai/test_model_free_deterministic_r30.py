"""Option 1: financial SQL is deterministic-only, with no model or SQL cache."""

from __future__ import annotations

import re
import sqlite3
from datetime import date

import pytest

from business_analyzer.ai import training
from business_analyzer.ai.answer_quality import present_answer
from business_analyzer.ai.base import AIVanna
from business_analyzer.ai.bi_api import ask_nl
from business_analyzer.ai.capability import preflight_question
from business_analyzer.ai.deterministic_sql import (
    DeterministicRefusal,
    deterministic_sql,
    route_deterministic,
)

TODAY = date(2026, 12, 17)


class _ExplodingCache:
    def __init__(self) -> None:
        self.get_calls = 0
        self.set_calls = 0

    def get(self, _key):
        self.get_calls += 1
        raise AssertionError("SQL cache must not be read")

    def set(self, _key, _value):
        self.set_calls += 1
        raise AssertionError("SQL cache must not be written")


def _bare_vanna():
    vn = object.__new__(AIVanna)
    vn._init_manager_report_context()
    vn.provider = "groq"
    vn._query_cache = _ExplodingCache()
    return vn


@pytest.fixture(autouse=True)
def _freeze(monkeypatch):
    monkeypatch.setattr(
        "business_analyzer.ai.deterministic_sql._business_today",
        lambda: TODAY,
    )


def test_model_is_unreachable_and_legacy_cache_is_never_used(monkeypatch):
    from vanna.legacy.openai import OpenAI_Chat

    calls = {"model": 0}

    def model_generate_sql(_self, *_args, **_kwargs):
        calls["model"] += 1
        raise AssertionError("model SQL path must not be invoked")

    monkeypatch.setattr(OpenAI_Chat, "generate_sql", model_generate_sql)
    vn = _bare_vanna()

    sql = AIVanna.generate_sql(vn, "Ventas sin IVA en noviembre de 2026")
    assert sql and "TotalSinIva" in sql
    with pytest.raises(DeterministicRefusal):
        AIVanna.generate_sql(vn, "Ventas por empleado en noviembre de 2026")

    assert calls["model"] == 0
    assert vn._query_cache.get_calls == 0
    assert vn._query_cache.set_calls == 0


def test_real_ask_nl_uses_the_deterministic_runtime_without_model(monkeypatch):
    vn = _bare_vanna()
    executed: list[str] = []

    class DB:
        def execute_readonly_query(self, sql, timeout=None):
            executed.append(sql)
            return [{"valor": 1}]

    vn.db = DB()

    class Parent:
        def generate_sql(self, *_args, **_kwargs):
            raise AssertionError("parent model path invoked")

    result = ask_nl("Ventas sin IVA en noviembre de 2026", vn=vn)
    assert result["ok"] is True
    assert len(executed) == 1
    assert "TotalSinIva" in executed[0]
    assert vn._query_cache.get_calls == 0
    assert vn._query_cache.set_calls == 0


PHASE1_ANSWER_QUESTIONS = {
    "Top 10 productos más vendidos por facturación este año",
    "Ventas mensuales del año actual",
    "Ventas de los últimos 30 días",
    "Ventas del Sika Center este año",
    "Ventas de Calle 5 este año",
    "Vendedores con mejor desempeño este mes",
    "Ventas de productos CEMEX en 2025",
    "Productos ACESCO más vendidos este año",
    "Dame los clientes top por facturación este mes",
}


def test_every_training_question_matches_its_answer_or_refuse_label():
    phase1 = [question for question, _sql in training.get_phase1_training_examples()]
    j3 = [question for question, _sql in training.get_j3system_training_examples()]
    answer_questions = PHASE1_ANSWER_QUESTIONS
    assert PHASE1_ANSWER_QUESTIONS <= set(phase1)
    assert not (set(j3) & PHASE1_ANSWER_QUESTIONS)

    for question in phase1 + j3:
        route = route_deterministic(question)
        if question in answer_questions:
            assert route.kind == "sql", question
            assert route.sql and route.sql.strip()
        else:
            assert route.kind == "refusal", question
            assert route.sql is None
            assert route.failure_kind in {"unsupported", "ambiguous"}, question
            preflight = preflight_question(question)
            assert preflight is not None and preflight["ok"] is False


def test_financial_questions_without_period_ask_for_one():
    for question in (
        "Top 10 clientes con mayor facturación",
        "Productos más vendidos por cantidad",
        "Ventas por departamento en el Huila",
    ):
        assert deterministic_sql(question) is None
        preflight = preflight_question(question)
        assert preflight is not None
        assert preflight["ok"] is False
        assert preflight["failure_kind"] == "ambiguous"
        assert "periodo" in preflight["error"].lower()


def test_default_sales_use_gross_sales_with_iva_and_disclose_it():
    question = "Ventas por vendedor en noviembre de 2026"
    sql = deterministic_sql(question)
    assert sql
    assert "SUM(TotalMasIva)" in sql
    assert "SUM(TotalSinIva)" not in sql
    presentation = present_answer(
        question,
        {"type": "df", "ok": True, "columns": ["valor"], "rows": [{"valor": 10}]},
    )["presentation"]
    assert presentation["vat_basis"] == "con_iva"
    assert any("TotalMasIva" in note for note in presentation["limitations"])


def test_reviewer_calculations_are_correct_or_refused():
    vendor = deterministic_sql("Ventas sin IVA por vendedor en noviembre de 2025")
    assert vendor
    assert "Fecha >= '2025-11-01'" in vendor and "Fecha < '2025-12-01'" in vendor
    assert "GROUP BY COALESCE(CONVERT(varchar(40), vendedor_codigo)" in vendor
    assert "JOIN" not in vendor.upper()
    assert "TOP 1" not in vendor.upper()

    brand = deterministic_sql("Ventas sin IVA por marca en noviembre de 2025")
    assert brand and "GROUP BY marca" in brand and "proveedor" not in brand

    sika_filter = deterministic_sql(
        "Ventas sin IVA de la marca SIKA en noviembre de 2025"
    )
    assert sika_filter
    assert "UPPER(LTRIM(RTRIM(marca))) = 'SIKA'" in sika_filter
    assert "NOT LIKE" not in sika_filter.upper()

    brand_rank = deterministic_sql(
        "Top 5 marcas por ventas sin IVA en noviembre de 2025"
    )
    assert brand_rank
    assert "TOP 5" in brand_rank
    assert "SUM(TotalSinIva)" in brand_rank
    assert "GROUP BY marca" in brand_rank
    assert "ORDER BY valor DESC" in brand_rank

    branch = deterministic_sql("Ventas sin IVA de FEF en noviembre de 2025")
    assert branch and "DocumentosCodigo = 'FEF'" in branch
    assert "DocumentosCodigo <> 'FEF'" not in branch

    ticket = deterministic_sql("Ticket promedio sin IVA en noviembre de 2025")
    assert ticket
    assert "SUM(TotalSinIva)" in ticket
    assert "COUNT(DISTINCT" in ticket
    assert "TercerosID" not in ticket

    weekday = deterministic_sql("Ventas sin IVA de los lunes de noviembre de 2025")
    assert weekday
    assert "DATEDIFF(day, CAST('19000101' AS date), Fecha)" in weekday
    assert "DATEPART" not in weekday.upper()
    assert "DATENAME" not in weekday.upper()
    assert ") = 0" in weekday

    weekday_group = deterministic_sql(
        "Ventas sin IVA por día de la semana en noviembre de 2025"
    )
    assert weekday_group
    assert "CASE" in weekday_group and "'Lunes'" in weekday_group
    assert "DATEPART" not in weekday_group.upper()
    assert "DATENAME" not in weekday_group.upper()

    credit = deterministic_sql("Ventas a crédito vs contado en noviembre de 2026")
    assert credit and "DiasCredito = 0" in credit

    document_type = deterministic_sql(
        "Comparación de ventas por tipo de documento en noviembre de 2025"
    )
    assert document_type and "Numero_Documentos" in document_type


def test_every_catalog_answer_refuses_unknown_qualifiers():
    from business_analyzer.ai.capability import definitional_answer
    from business_analyzer.bi_acceptance.catalog import questions

    for item in questions():
        if item["comparison"] in {"unsupported", "ambiguous", "unavailable"}:
            continue
        if definitional_answer(item["question"]):
            continue
        for suffix in (" por empleado", " con descuento"):
            question = item["question"] + suffix
            assert deterministic_sql(question) is None, question
            preflight = preflight_question(question)
            assert preflight is not None and preflight["ok"] is False, question


def test_unknown_qualifiers_refuse_before_sql():
    class Exploding:
        def __init__(self):
            self.calls = 0
            self.db_sql = []

        def generate_sql(self, **_kwargs):
            self.calls += 1
            raise AssertionError("unrecognized qualification must not call engine")

    for question in (
        "Ventas sin IVA en noviembre de 2026 por empleado",
        "Ventas sin IVA en noviembre de 2026 con descuento",
        "Ventas sin IVA en noviembre de 2026 solo de clientes",
        "Ventas sin IVA en noviembre de 2026 por empleado y canal",
    ):
        engine = Exploding()
        result = ask_nl(question, vn=engine)
        assert result["ok"] is False
        assert result["failure_kind"] in {"unsupported", "ambiguous"}
        assert engine.calls == 0
        assert engine.db_sql == []
        assert result.get("sql") in {None, ""}


def _sqlite_sql(sql: str) -> str:
    text = re.sub(
        r"(?i),\s*MAX\((?:VendedorFactura|ArticulosNombre|TercerosNombres)\)\s+AS\s+nombre",
        "",
        sql,
    )
    text = re.sub(r"(?i)\b(decimal|numeric)\s*\(\s*\d+\s*,\s*\d+\s*\)", "REAL", text)
    text = re.sub(
        r"(?i)CONVERT\(varchar\(40\),\s*vendedor_codigo\)",
        "CAST(vendedor_codigo AS TEXT)",
        text,
    )
    text = re.sub(
        r"(?i)CONVERT\(varchar\(10\),\s*Fecha,\s*120\)",
        "Fecha",
        text,
    )
    text = re.sub(r"(?i)\bSELECT\s+TOP\s+\(?\s*\d+\s*\)?", "SELECT ", text)
    return text


def _fixture_connection():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE banco_datos (
            Fecha TEXT,
            DocumentosCodigo TEXT,
            NumeroDocumento TEXT,
            TotalSinIva REAL,
            TotalMasIva REAL,
            ValorCosto REAL,
            Cantidad REAL,
            marca TEXT,
            proveedor TEXT,
            ArticulosCodigo TEXT,
            categoria TEXT,
            vendedor_codigo TEXT,
            TercerosID TEXT
        )
        """
    )
    rows = [
        ("2026-11-02", "FED", "1", 100, 119, 0, 1, "", "P1", "A1", "", "V1", "C1"),
        ("2026-11-03", "FET", "2", 50, 59.5, 0, 1, "SIKA", "", "A2", "CAT1", "", "C2"),
        (
            "2026-11-04",
            "FED",
            "3",
            25,
            29.75,
            0,
            1,
            "CEMEX",
            "P2",
            "A1",
            "CAT1",
            "V2",
            "C1",
        ),
        ("2026-11-05", "FED", "4", 0, 0, 0, 1, None, None, "A2", None, None, "C3"),
    ]
    conn.executemany(
        "INSERT INTO banco_datos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                row[0],
                row[1],
                row[2],
                row[3],
                row[4],
                row[5],
                row[6],
                row[7],
                row[8],
                row[9],
                row[10],
                row[11],
                row[12],
            )
            for row in rows
        ],
    )
    conn.commit()
    return conn


def test_grouped_totals_add_up_including_blank_names():
    conn = _fixture_connection()
    try:
        total_sql = deterministic_sql("Ventas sin IVA en noviembre de 2026")
        total = conn.execute(_sqlite_sql(total_sql)).fetchone()[0]
        questions = (
            "Ventas sin IVA por sucursal en noviembre de 2026",
            "Ventas sin IVA por vendedor en noviembre de 2026",
            "Ventas sin IVA por marca en noviembre de 2026",
            "Ventas sin IVA por categoría en noviembre de 2026",
            "Ventas sin IVA por día en noviembre de 2026",
        )
        for question in questions:
            sql = deterministic_sql(question)
            assert sql, question
            values = [row[1] for row in conn.execute(_sqlite_sql(sql))]
            assert sum(values) == pytest.approx(total), question
    finally:
        conn.close()


def test_weekday_filter_executes_independently_of_datefirst_and_language():
    conn = _fixture_connection()
    conn.create_function(
        "DATEDIFF",
        3,
        lambda _part, start, end: (
            date.fromisoformat(str(end)) - date(1900, 1, 1)
        ).days,
    )
    try:
        sql = deterministic_sql("Ventas sin IVA de los lunes de noviembre de 2025")
        assert sql
        translated = (
            _sqlite_sql(sql)
            .replace("CAST('19000101' AS date)", "'19000101'")
            .replace("DATEDIFF(day,", "DATEDIFF('day',")
        )
        # 2025-11-03 is Monday; 2025-11-04 is Tuesday.
        conn.executemany(
            "INSERT INTO banco_datos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    "2025-11-03",
                    "FED",
                    "10",
                    77,
                    91.63,
                    0,
                    1,
                    "M",
                    "P",
                    "A",
                    "C",
                    "V",
                    "T",
                ),
                (
                    "2025-11-04",
                    "FED",
                    "11",
                    11,
                    13.09,
                    0,
                    1,
                    "M",
                    "P",
                    "A",
                    "C",
                    "V",
                    "T",
                ),
            ],
        )
        assert conn.execute(translated).fetchone()[0] == pytest.approx(77)
    finally:
        conn.close()
