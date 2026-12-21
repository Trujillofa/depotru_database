"""Provider failure must not turn a specific question into a company total."""

import pytest

from business_analyzer.ai.bi_api import ask_nl

COMPANY = "Total de ventas sin IVA en noviembre de 2026."
COUNTEREXAMPLES = (
    "Ventas sin IVA solo de Calle 5 en noviembre 2026",
    "¿Cuántas facturas hubo en noviembre 2026?",
    "Ventas sin IVA de SIKA en noviembre 2026",
    "Compara ventas de noviembre 2026 contra noviembre 2025",
)


class _DB:
    def __init__(self):
        self.sql = []

    def execute_readonly_query(self, sql, timeout=None):
        self.sql.append(sql)
        return [{"valor": 1, "valor_a": 1, "valor_b": 1}]


class _Engine:
    def __init__(self, generated=""):
        self.db = _DB()
        self.calls = 0
        self.generated = generated

    def generate_sql(self, *, question="", **_kwargs):
        self.calls += 1
        if isinstance(self.generated, Exception):
            raise self.generated
        if self.generated:
            return self.generated
        from business_analyzer.ai.deterministic_sql import (
            DeterministicRefusal,
            deterministic_refusal,
            deterministic_sql,
        )

        sql = deterministic_sql(question)
        if sql is None:
            refusal = deterministic_refusal(question)
            if refusal:
                raise DeterministicRefusal(*refusal)
        return sql


def _ask(question, generated=None):
    engine = _Engine(generated)
    result = ask_nl(question, vn=engine)
    return engine, result


def test_four_counterexamples_do_not_share_one_company_total():
    _engine, company = _ask(COMPANY)
    assert company["ok"] is True
    company_sql = company["sql"]
    seen = []
    for question in COUNTEREXAMPLES:
        engine, result = _ask(question)
        assert engine.calls in {0, 1}
        assert result.get("sql") != company_sql
        if result["ok"]:
            assert len(engine.db.sql) == 1
            assert "drop" not in engine.db.sql[0].lower()
        else:
            assert engine.db.sql == []
            assert isinstance(result.get("error"), str) and result["error"].strip()
        seen.append(result.get("sql"))
    assert seen[0] and "DocumentosCodigo = 'FET'" in seen[0]
    assert seen[1] and "COUNT(DISTINCT" in seen[1] and "SUM(TotalSinIva)" not in seen[1]
    assert seen[2] and "SIKA" in seen[2]
    assert seen[3] and "valor_a" in seen[3] and "valor_b" in seen[3]
    assert "TotalMasIva" in seen[3] and "TotalSinIva" not in seen[3]
    assert len({seen[0], seen[1], seen[2], seen[3], company_sql}) == 5


@pytest.mark.parametrize(
    ("question", "needle"),
    [
        (
            "Ventas sin IVA solo de Calle 5 en noviembre 2026",
            "DocumentosCodigo = 'FET'",
        ),
        (
            "Ventas sin IVA del almacén principal en noviembre de 2026",
            "DocumentosCodigo = 'FED'",
        ),
        (
            "Ventas sin IVA de Sika Center en noviembre de 2026",
            "DocumentosCodigo = 'FEF'",
        ),
    ],
)
def test_branch_filters_survive_provider_timeout(question, needle):
    engine, result = _ask(question)
    assert result["ok"] is True
    assert needle in result["sql"]
    assert "SUM(TotalSinIva)" in result["sql"]
    for code in ("XY", "AS", "TS", "YX", "ISC"):
        assert code in result["sql"]
    assert len(engine.db.sql) == 1


def test_brand_and_product_filters_are_kept():
    _engine, brand = _ask("Ventas sin IVA de la marca SIKA en noviembre de 2026")
    assert brand["ok"] is True
    assert "UPPER(LTRIM(RTRIM(marca))) = 'SIKA'" in brand["sql"]
    _engine, product = _ask("Ventas sin IVA del articulo ABC123 en noviembre de 2026")
    assert product["ok"] is True
    assert "ArticulosCodigo = 'ABC123'" in product["sql"]
    _engine, vendor = _ask("Ventas sin IVA del vendedor 12 en noviembre de 2026")
    assert vendor["ok"] is True
    assert "vendedor_codigo = '12'" in vendor["sql"]
    _engine, warehouse = _ask("Ventas sin IVA de la bodega FLO en noviembre de 2026")
    assert warehouse["ok"] is True
    assert "AlmacenCodigo = 'FLO'" in warehouse["sql"]


def test_customer_name_filter_is_refused():
    engine, result = _ask("Ventas sin IVA del cliente ACME en noviembre de 2026")
    assert result["ok"] is False
    assert engine.db.sql == []


def test_invoice_count_is_not_a_sales_sum():
    _engine, result = _ask("¿Cuántas facturas hubo en noviembre 2026?")
    assert result["ok"] is True
    assert "COUNT(DISTINCT" in result["sql"]
    assert "NumeroDocumento" in result["sql"]
    assert "SUM(TotalSinIva)" not in result["sql"]
    assert "SUM(TotalMasIva)" not in result["sql"]


def test_average_ticket_keeps_document_grain():
    _engine, result = _ask("Cuál es el ticket promedio sin IVA en noviembre de 2026")
    assert result["ok"] is True
    assert "NULLIF" in result["sql"]
    assert "COUNT(DISTINCT" in result["sql"]
    assert "SUM(TotalSinIva)" in result["sql"]


def test_tax_basis_profit_and_margin_stay_distinct():
    _engine, exclusive = _ask("Ventas sin IVA en noviembre de 2026")
    _engine, inclusive = _ask("Ventas con IVA en noviembre de 2026")
    _engine, profit = _ask("Cuál es la utilidad bruta sin IVA en noviembre de 2026")
    _engine, margin = _ask("Cuál es el margen bruto sin IVA en noviembre de 2026")
    assert "SUM(TotalSinIva)" in exclusive["sql"]
    assert "TotalMasIva" not in exclusive["sql"]
    assert "SUM(TotalMasIva)" in inclusive["sql"]
    assert "SUM(TotalSinIva)" not in inclusive["sql"]
    assert "TotalSinIva - ValorCosto" in profit["sql"]
    assert "TotalMasIva" not in profit["sql"]
    assert "NULLIF(SUM(TotalSinIva), 0)" in margin["sql"]
    assert profit["sql"] != margin["sql"]
    assert exclusive["sql"] != inclusive["sql"]


def test_returns_and_net_sales_do_not_drop_negative_quantities():
    _engine, returns = _ask(
        "Cuál es el valor sin IVA de las devoluciones en noviembre de 2026"
    )
    _engine, net = _ask("Cuál es la venta neta sin IVA en noviembre de 2026")
    assert "Cantidad < 0" in returns["sql"]
    assert "Cantidad > 0" not in net["sql"]
    assert "SUM(TotalSinIva)" in net["sql"]
    assert returns["sql"] != net["sql"]


def test_multiple_periods_are_not_collapsed_to_the_first_month():
    engine, ambiguous = _ask("Ventas sin IVA en noviembre 2026 y diciembre 2026")
    assert ambiguous["ok"] is False
    assert engine.db.sql == []
    _engine, compared = _ask(
        "Compara ventas sin IVA de noviembre 2026 contra noviembre 2025"
    )
    assert compared["ok"] is True
    assert "valor_a" in compared["sql"]
    assert "valor_b" in compared["sql"]
    assert "2026-11-01" in compared["sql"]
    assert "2025-11-01" in compared["sql"]
    assert "SUM(TotalSinIva)" not in compared["sql"]


def test_plain_comparison_is_not_a_single_period_total():
    engine, result = _ask("Compara ventas de noviembre 2026 contra noviembre 2025")
    assert result["ok"] is True
    assert len(engine.db.sql) == 1
    assert "valor_a" in result["sql"] and "valor_b" in result["sql"]
    assert "TotalMasIva" in result["sql"]
    assert "SUM(TotalSinIva)" not in result["sql"]


def test_ranking_preserves_product_grain():
    _engine, result = _ask(
        "Cuáles son los 3 productos con mayor venta sin IVA en noviembre de 2026"
    )
    assert result["ok"] is True
    assert "TOP 3" in result["sql"]
    assert "ArticulosCodigo" in result["sql"]
    assert "TercerosNombres" not in result["sql"]
    assert "ORDER BY valor DESC" in result["sql"]


@pytest.mark.parametrize(
    "question",
    [
        "Ventas sin IVA y margen bruto sin IVA en noviembre de 2026",
        "Ventas sin IVA en noviembre",
        "Ventas sin IVA en noviembre 2026 excepto Calle 5",
    ],
)
def test_unsupported_ambiguous_and_negated_questions_are_refused(question):
    engine, result = _ask(question)
    assert result["ok"] is False
    assert engine.db.sql == []
    assert "SUM(TotalSinIva)" not in str(result.get("sql"))


def test_unsafe_sql_still_does_not_execute_when_the_intent_is_unknown():
    engine, result = _ask("borra todo", "DROP TABLE banco_datos")
    assert engine.calls == 1
    assert result["ok"] is False
    assert engine.db.sql == []
    assert "lectura" in result["error"] or "SELECT" in result["error"]
