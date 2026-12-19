"""R28 independent compound-query, permutation, and SQL-verification coverage."""

from __future__ import annotations

import itertools

import pytest

from business_analyzer.ai.capability import preflight_question
from business_analyzer.ai.deterministic_sql import (
    deterministic_sql,
    route_deterministic,
)
from business_analyzer.ai.query_semantics import (
    parse_business_query,
    semantic_sql_issues,
    validate_semantic_sql,
)

METRIC_PHRASES = (
    "ventas sin IVA",
    "ventas con IVA",
    "costo",
    "utilidad bruta",
    "margen bruto",
    "IVA",
    "cantidad neta vendida",
)
OPERATION_PHRASES = (
    "total de ventas",
    "ticket promedio",
    "promedio diario de ventas",
    "número de ventas",
    "total de costo",
    "número de facturas",
)
COUNT_ENTITIES = (
    "ventas",
    "facturas",
    "documentos",
    "clientes",
    "productos",
    "marcas",
    "categorías",
    "proveedores",
    "vendedores",
    "líneas",
)
CONJUNCTIONS = (" y ", " además de ", " junto con ", ", ")
PERIOD_PAIRS = ("en noviembre de 2025", "cada mes de 2025 hasta junio")


def _assert_refused(question: str) -> None:
    route = route_deterministic(question)
    assert route.kind == "refusal", question
    assert route.sql is None
    assert route.failure_kind in {"unsupported", "ambiguous"}
    assert deterministic_sql(question) is None
    preflight = preflight_question(question)
    assert preflight is not None
    assert preflight["ok"] is False
    assert preflight["sql"] is None
    assert preflight["failure_kind"] == route.failure_kind


REVIEWER_COUNTEREXAMPLES = (
    "IVA y el total de ventas cada mes de 2025 hasta junio",
    "¿Cuáles fueron el IVA y el total de ventas cada mes de 2025 hasta junio?",
    "Ventas y el IVA de las ventas cada mes de 2025 hasta junio",
    "¿Cuáles fueron las ventas y el IVA de las ventas cada mes de 2025 hasta junio?",
    "¿Cuáles fueron el total y el promedio diario de ventas cada mes de 2025 hasta junio?",
    "¿Cuáles fueron el total de ventas y el ticket promedio cada mes de 2025 hasta junio?",
    "¿Cuáles fueron el número de ventas y el total de ventas cada mes de 2025 hasta junio?",
    "¿Cuáles fueron el número de facturas y clientes cada mes de 2025 hasta junio?",
    "¿Cuáles fueron la cantidad de clientes y documentos cada mes de 2025 hasta junio?",
    "¿Cuáles fueron las ventas sin IVA y el ticket promedio cada mes de 2025 hasta junio?",
    "Total y promedio diario de ventas cada mes de 2025 hasta junio",
    "Total y promedio diario de ventas cada mes de 2025 hasta junio",
    "Total de ventas y ticket promedio cada mes de 2025 hasta junio",
    "Número de ventas y total de ventas cada mes de 2025 hasta junio",
    "Número de facturas y clientes cada mes de 2025 hasta junio",
    "Cantidad de clientes y documentos cada mes de 2025 hasta junio",
    "Ventas sin IVA y ticket promedio cada mes de 2025 hasta junio",
    "ticket promedio y total de ventas con IVA cada mes de 2025 hasta junio",
    "Ventas e IVA en noviembre de 2025",
    "Ventas sin IVA y con IVA en noviembre de 2025",
    "Ventas con IVA y sin IVA en noviembre de 2025",
    "¿Cuántos documentos y clientes hubo en noviembre de 2025?",
    "¿Cuántas ventas y clientes hubo en noviembre de 2025?",
    "¿Cuántas facturas e IVA hubo en noviembre de 2025?",
    "¿Cuántos productos y documentos hubo en noviembre de 2025?",
    "ventas, costo y utilidad en noviembre de 2025",
    "utilidad, costo y ventas en noviembre de 2025",
)


@pytest.mark.parametrize("question", REVIEWER_COUNTEREXAMPLES)
def test_reviewer_compound_counterexamples_are_refused_before_sql(question):
    _assert_refused(question)
    query = parse_business_query(question)
    assert query.conflict is True
    assert query.reason


def test_structured_parser_represents_independent_components_and_totals():
    single_tax = parse_business_query("IVA de las ventas cada mes de 2025 hasta junio")
    assert single_tax.conflict is False
    assert [(e.metric, e.aggregation) for e in single_tax.expressions] == [
        ("tax", "sum")
    ]
    assert single_tax.operations == ("sum",)

    reversed_compound = parse_business_query(
        "IVA y el total de ventas cada mes de 2025 hasta junio"
    )
    assert reversed_compound.conflict is True
    assert {e.metric for e in reversed_compound.expressions} == {"sales", "tax"}

    explicit_total = parse_business_query(
        "Total y promedio diario de ventas cada mes de 2025 hasta junio"
    )
    assert explicit_total.conflict is True
    assert explicit_total.operations == ("sum", "daily_average")
    assert {e.aggregation for e in explicit_total.expressions} == {
        "sum",
        "daily_average",
    }

    count_entities = parse_business_query(
        "Número de facturas y clientes cada mes de 2025 hasta junio"
    )
    assert count_entities.conflict is True
    assert count_entities.count_entities == ("invoices", "customers")
    assert {e.entity for e in count_entities.expressions} == {
        "invoices",
        "customers",
    }

    coordinated_ticket = parse_business_query(
        "Ventas sin IVA y ticket promedio cada mes de 2025 hasta junio"
    )
    assert coordinated_ticket.conflict is True
    assert {e.aggregation for e in coordinated_ticket.expressions} == {
        "sum",
        "ticket",
    }


def test_explicit_total_is_not_lost_and_count_modifier_total_stays_count():
    assert parse_business_query(
        "Número total de facturas en noviembre de 2025"
    ).operations == ("count",)
    assert parse_business_query(
        "Total de ventas sin IVA en noviembre de 2025"
    ).operations == ("sum",)
    assert parse_business_query(
        "Total de ventas y ticket promedio en noviembre de 2025"
    ).operations == ("sum", "ticket")
    assert parse_business_query(
        "Total y promedio diario de ventas en noviembre de 2025"
    ).operations == ("sum", "daily_average")
    assert parse_business_query(
        "Número de ventas y total de ventas en noviembre de 2025"
    ).operations == ("count", "sum")


def test_count_entity_registry_detects_all_coordinated_entities():
    query = parse_business_query(
        "¿Cuántos productos y documentos hubo en noviembre de 2025?"
    )
    assert query.count_entities == ("products", "documents")
    assert query.conflict is True


# Independent permutation coverage: 21 metric pairs x 2 orders x 3 conjunctions x
# 2 periods = 252 questions; 15 operation pairs x 2 orders x 2 conjunctions = 60;
# 45 count-entity pairs x 2 orders x 2 conjunctions = 180. 492 generated cases.
METRIC_PAIR_CASES = tuple(
    f"¿Cuál fue {left}{conjunction}{right} {period}?"
    for left, right in itertools.combinations(METRIC_PHRASES, 2)
    for conjunction, period in itertools.product(
        (" y ", " además de ", ", "), PERIOD_PAIRS
    )
) + tuple(
    f"¿Cuál fue {right}{conjunction}{left} {period}?"
    for left, right in itertools.combinations(METRIC_PHRASES, 2)
    for conjunction, period in itertools.product(
        (" y ", " además de ", ", "), PERIOD_PAIRS
    )
)

OPERATION_PAIR_CASES = tuple(
    f"¿Cuál fue {left}{conjunction}{right} en noviembre de 2025?"
    for left, right in itertools.combinations(OPERATION_PHRASES, 2)
    for conjunction in (" y ", ", ")
) + tuple(
    f"¿Cuál fue {right}{conjunction}{left} en noviembre de 2025?"
    for left, right in itertools.combinations(OPERATION_PHRASES, 2)
    for conjunction in (" y ", ", ")
)

COUNT_PAIR_CASES = tuple(
    f"¿Cuántos {left}{conjunction}{right} hubo en noviembre de 2025?"
    for left, right in itertools.combinations(COUNT_ENTITIES, 2)
    for conjunction in (" y ", ", ")
) + tuple(
    f"¿Cuántos {right}{conjunction}{left} hubo en noviembre de 2025?"
    for left, right in itertools.combinations(COUNT_ENTITIES, 2)
    for conjunction in (" y ", ", ")
)


@pytest.mark.parametrize("question", METRIC_PAIR_CASES)
def test_metric_pair_permutations_are_refused(question):
    query = parse_business_query(question)
    assert query.conflict is True
    _assert_refused(question)


@pytest.mark.parametrize("question", OPERATION_PAIR_CASES)
def test_operation_pair_permutations_are_refused(question):
    query = parse_business_query(question)
    assert query.conflict is True
    _assert_refused(question)


@pytest.mark.parametrize("question", COUNT_PAIR_CASES)
def test_count_entity_pair_permutations_are_refused(question):
    query = parse_business_query(question)
    assert query.conflict is True
    assert len(query.count_entities) >= 2
    _assert_refused(question)


VALID_SINGLE_CONTROLS = (
    "Total de ventas sin IVA en noviembre de 2025",
    "Total de ventas con IVA en noviembre de 2025",
    "Costo de ventas en noviembre de 2025",
    "Utilidad bruta en noviembre de 2025",
    "Margen bruto en noviembre de 2025",
    "Cantidad neta vendida en noviembre de 2025",
    "IVA de las ventas en noviembre de 2025",
    "IVA de ventas en noviembre de 2025",
    "IVA de las ventas cada mes de 2025 hasta junio",
    "Número total de facturas en noviembre de 2025",
    "Cantidad total de ventas en noviembre de 2025",
    "Número de ventas sin IVA en noviembre de 2025",
    "Número de facturas con IVA cada mes de 2025 hasta junio",
    "Número de documentos en noviembre de 2025",
    "Promedio diario de ventas con IVA cada mes de 2025 hasta junio",
    "Promedio diario de costo cada mes de 2025 hasta junio",
    "Ticket promedio de ventas sin IVA cada mes de 2025 hasta junio",
    "Ticket promedio con IVA en noviembre de 2025",
    "¿Cuántos clientes distintos compraron en noviembre de 2025?",
    "¿Cuántos productos tuvieron utilidad bruta negativa en noviembre de 2025?",
    "¿Cuántas líneas con cantidad negativa hubo en noviembre de 2025?",
    "Muestra la venta sin IVA de cada mes de 2025 hasta noviembre.",
)


@pytest.mark.parametrize("question", VALID_SINGLE_CONTROLS)
def test_valid_single_calculations_survive_semantic_verification(question):
    route = route_deterministic(question)
    assert route.kind == "sql", question
    assert route.sql
    query = parse_business_query(question)
    assert query.conflict is False
    assert semantic_sql_issues(query, route.sql) == ()
    assert validate_semantic_sql(question, route.sql) is True


def test_semantic_sql_verifier_rejects_wrong_or_missing_calculations():
    valid_with_iva = deterministic_sql("Total de ventas con IVA en noviembre de 2025")
    assert valid_with_iva
    assert validate_semantic_sql(
        "Total de ventas con IVA en noviembre de 2025", valid_with_iva
    )
    wrong_basis = valid_with_iva.replace("TotalMasIva", "TotalSinIva")
    assert (
        validate_semantic_sql(
            "Total de ventas con IVA en noviembre de 2025", wrong_basis
        )
        is False
    )

    ticket_question = "Ticket promedio con IVA en noviembre de 2025"
    ticket_sql = deterministic_sql(ticket_question)
    assert ticket_sql
    assert validate_semantic_sql(ticket_question, ticket_sql) is True
    assert (
        validate_semantic_sql(
            ticket_question, "SELECT SUM(TotalMasIva) AS valor FROM banco_datos"
        )
        is False
    )

    invoice_count = "Número total de facturas en noviembre de 2025"
    assert (
        validate_semantic_sql(
            invoice_count, "SELECT COUNT(DISTINCT TercerosID) AS valor FROM banco_datos"
        )
        is False
    )

    branch_question = "Ventas sin IVA de Calle 5 en noviembre de 2025"
    branch_sql = deterministic_sql(branch_question)
    assert branch_sql
    assert validate_semantic_sql(branch_question, branch_sql) is True
    assert (
        validate_semantic_sql(branch_question, branch_sql.replace("FET", "FED"))
        is False
    )

    monthly_question = "Muestra la venta sin IVA de cada mes de 2025 hasta noviembre."
    monthly_sql = deterministic_sql(monthly_question)
    assert monthly_sql
    assert (
        validate_semantic_sql(
            monthly_question, "SELECT SUM(TotalSinIva) AS valor FROM banco_datos"
        )
        is False
    )

    period_question = "Total de ventas sin IVA en noviembre de 2025"
    period_sql = deterministic_sql(period_question)
    assert period_sql
    assert validate_semantic_sql(period_question, period_sql) is True
    assert (
        validate_semantic_sql(period_question, period_sql.replace("2025", "2030"))
        is False
    )

    conflict_question = "Total de ventas y ticket promedio cada mes de 2025 hasta junio"
    assert (
        validate_semantic_sql(
            conflict_question,
            "SELECT SUM(TotalSinIva) AS valor FROM banco_datos WHERE Fecha >= '2025-01-01'",
        )
        is False
    )


def test_multi_branch_question_never_answers_only_one_branch():
    question = "Ventas de FED y FEF en noviembre de 2025"
    route = route_deterministic(question)
    assert route.kind in {"sql", "refusal"}
    query = parse_business_query(question)
    assert query.conflict is False
    if route.kind == "sql":
        assert route.sql
        assert "fed" in route.sql.lower() and "fef" in route.sql.lower()
        assert validate_semantic_sql(question, route.sql) is True


def test_cached_model_sql_is_discarded_when_semantics_do_not_match():
    from unittest.mock import MagicMock

    from business_analyzer.ai.base import AIVanna

    vn = object.__new__(AIVanna)
    vn._init_manager_report_context()
    vn._query_cache = MagicMock()
    vn._query_cache.get.return_value = "SELECT 1 AS valor"
    vn.provider = "groq"
    question = "Top 10 productos más vendidos por facturación este año"
    sql = AIVanna.generate_sql(vn, question)
    assert sql
    assert "select 1" not in sql.lower()
    vn._query_cache.set.assert_called_with(question, sql)


def test_stale_cache_is_not_revalidated_for_rejected_compounds(monkeypatch):
    from business_analyzer.ai.bi_api import ask_nl

    class ExplodingEngine:
        def __init__(self) -> None:
            self.calls = 0

        def generate_sql(self, **kwargs):
            self.calls += 1
            raise AssertionError("model must not be invoked for compound refusal")

    engine = ExplodingEngine()
    result = ask_nl("IVA y el total de ventas cada mes de 2025 hasta junio", vn=engine)
    assert result["ok"] is False
    assert result["failure_kind"] in {"unsupported", "ambiguous"}
    assert engine.calls == 0
    assert result.get("sql") in {None, ""}
