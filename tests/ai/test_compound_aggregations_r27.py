"""R27 compound aggregation and independent denominator/grouping coverage."""

from __future__ import annotations

import pytest

from business_analyzer.ai.capability import preflight_question
from business_analyzer.ai.deterministic_sql import (
    _fold,
    _parse_aggregate_semantics,
    deterministic_sql,
    route_deterministic,
)

PERIODS = (
    "en noviembre de 2025",
    "en el año 2025",
    "cada mes de 2025 hasta junio",
)

TAXED_ENTITIES = (
    ("ventas", ""),
    ("ventas", " sin IVA"),
    ("ventas", " con IVA"),
    ("facturas", ""),
    ("facturas", " sin IVA"),
    ("facturas", " con IVA"),
    ("documentos", ""),
)

COMPOUND_CASES = [
    f"promedio diario del número de {entity}{tax} {period}"
    for entity, tax in TAXED_ENTITIES
    for period in PERIODS
]
COMPOUND_CASES += [
    f"promedio del número de {entity}{tax} {period}"
    for entity, tax in TAXED_ENTITIES
    for period in PERIODS
]
COMPOUND_CASES += [
    f"ticket promedio diario{tax} {period}"
    for period in PERIODS
    for tax in ("", " con IVA", " sin IVA")
]
COMPOUND_CASES += [
    f"ticket promedio del número de {entity}{tax} {period}"
    for entity, tax in TAXED_ENTITIES
    for period in PERIODS
]
COMPOUND_CASES += [
    f"ticket promedio mínimo de ventas{tax} {period}"
    for period in PERIODS
    for tax in ("", " con IVA")
]
COMPOUND_CASES += [
    f"promedio diario mínimo de ventas{tax} {period}"
    for period in PERIODS
    for tax in ("", " con IVA")
]
COMPOUND_CASES += [
    f"mínimo número de ventas{tax} {period}"
    for period in PERIODS
    for tax in ("", " sin IVA")
]
COMPOUND_CASES += [
    f"cuántas ventas en promedio diario{tax} {period}"
    for period in PERIODS
    for tax in ("", " con IVA")
]
COMPOUND_CASES += [
    f"promedio diario de cantidad de ventas{tax} {period}"
    for period in PERIODS
    for tax in ("", " sin IVA")
]
COMPOUND_CASES += [
    f"número promedio de ventas{tax} {period}"
    for period in PERIODS
    for tax in ("", " sin IVA")
]

COMBINED_METRIC_CASES = [
    f"{prefix} {period}"
    for period in PERIODS
    for prefix in (
        "ventas y el IVA",
        "ventas e IVA",
        "ventas más IVA",
        "ventas sin IVA y el IVA",
        "ventas con IVA e IVA",
        "total de ventas y el IVA",
        "promedio diario de ventas y el IVA",
        "ticket promedio de ventas y el IVA",
        "ventas y facturas",
        "cuántas ventas y facturas hubo",
        "número de ventas y documentos",
        "número de facturas y ventas",
        "cuántos documentos y ventas hubo",
        "número de documentos y facturas",
    )
]


@pytest.mark.parametrize(
    ("question", "operations", "denominator", "grouping"),
    [
        (
            "número de ventas sin IVA cada mes de 2025 hasta junio",
            ("count",),
            None,
            "month",
        ),
        (
            "promedio diario de ventas con IVA cada mes de 2025 hasta junio",
            ("daily_average",),
            "day",
            "month",
        ),
        (
            "ticket promedio con IVA cada mes de 2025 hasta junio",
            ("ticket",),
            "document",
            "month",
        ),
        (
            "margen bruto cada mes de 2025 hasta junio",
            ("margin_ratio",),
            "sales",
            "month",
        ),
        (
            "IVA de las ventas cada mes de 2025 hasta junio",
            ("sum",),
            None,
            "month",
        ),
    ],
)
def test_single_operation_parses_denominator_and_grouping(
    question, operations, denominator, grouping
):
    semantics = _parse_aggregate_semantics(_fold(question))
    assert semantics is not None
    assert semantics.operations == operations
    assert semantics.denominator == denominator
    assert semantics.grouping == grouping
    assert semantics.conflict is False
    route = route_deterministic(question)
    assert route.kind == "sql", question
    assert route.sql


@pytest.mark.parametrize(
    ("question", "operations", "metrics"),
    [
        (
            "promedio diario del número de ventas cada mes de 2025 hasta junio",
            ("count", "daily_average"),
            ("sales",),
        ),
        (
            "promedio diario de cantidad de ventas cada mes de 2025 hasta junio",
            ("count", "daily_average"),
            ("sales",),
        ),
        (
            "ticket promedio diario con IVA cada mes de 2025 hasta junio",
            ("daily_average", "ticket"),
            ("sales",),
        ),
        (
            "ticket promedio del número de ventas cada mes de 2025 hasta junio",
            ("count", "ticket"),
            ("sales",),
        ),
        (
            "promedio diario del número de facturas cada mes de 2025 hasta junio",
            ("count", "daily_average"),
            ("sales",),
        ),
        (
            "promedio diario del número de documentos en noviembre de 2025",
            ("count", "daily_average"),
            ("documents",),
        ),
        (
            "ventas y el IVA cada mes de 2025 hasta junio",
            ("sum",),
            ("tax", "sales"),
        ),
        (
            "ventas e IVA cada mes de 2025 hasta junio",
            ("sum",),
            ("tax", "sales"),
        ),
        (
            "ventas sin IVA y el IVA cada mes de 2025 hasta junio",
            ("sum",),
            ("tax", "sales"),
        ),
        (
            "ventas con IVA e IVA cada mes de 2025 hasta junio",
            ("sum",),
            ("tax", "sales"),
        ),
        (
            "cuántas ventas y facturas hubo cada mes de 2025 hasta junio",
            ("count",),
            ("sales",),
        ),
        (
            "cuántos documentos y ventas hubo en noviembre de 2025",
            ("count",),
            ("sales", "documents"),
        ),
    ],
)
def test_compound_semantics_are_marked_conflict(question, operations, metrics):
    semantics = _parse_aggregate_semantics(_fold(question))
    assert semantics is not None
    assert semantics.operations == operations
    assert semantics.metrics == metrics
    assert semantics.conflict is True
    if len(operations) > 1:
        assert semantics.aggregation == "compound"
        assert semantics.denominator is None


@pytest.mark.parametrize(
    "question",
    COMPOUND_CASES
    + COMBINED_METRIC_CASES
    + [
        "¿Cuál fue el promedio diario del número de ventas cada mes de 2025 hasta junio?",
        "¿Cuál fue el ticket promedio diario con IVA cada mes de 2025 hasta junio?",
        "¿Cuáles fueron las ventas y el IVA cada mes de 2025 hasta junio?",
        "ventas sin IVA y el IVA en noviembre de 2025",
        "ventas con IVA y el IVA en noviembre de 2025",
        "ventas sin IVA y el IVA en el año 2025",
        "cuántas ventas y facturas hubo en noviembre de 2025",
        "cuántas ventas y facturas hubo en el año 2025",
        "número promedio de ventas en noviembre de 2025",
        "promedio del número de ventas sin IVA cada mes de 2025 hasta junio",
    ],
)
def test_compound_questions_never_reach_sql(question):
    assert deterministic_sql(question) is None
    route = route_deterministic(question)
    assert route.kind == "refusal", question
    assert route.sql is None
    assert route.failure_kind in {"unsupported", "ambiguous"}
    preflight = preflight_question(question)
    assert preflight is not None
    assert preflight["ok"] is False
    assert preflight["failure_kind"] == route.failure_kind
    assert preflight["sql"] is None


@pytest.mark.parametrize(
    ("question", "fragment"),
    [
        (
            "promedio diario de ventas con IVA cada mes de 2025 hasta junio",
            "avg(dias.total_dia)",
        ),
        (
            "ticket promedio con IVA cada mes de 2025 hasta junio",
            "NULLIF(COUNT(DISTINCT CASE",
        ),
        (
            "número de ventas sin IVA cada mes de 2025 hasta junio",
            "COUNT(DISTINCT",
        ),
        (
            "IVA en las ventas cada mes de 2025 hasta junio",
            "SUM((TotalMasIva - TotalSinIva))",
        ),
    ],
)
def test_valid_single_operation_controls_keep_their_own_calculation(question, fragment):
    route = route_deterministic(question)
    assert route.kind == "sql", question
    assert fragment.lower() in (route.sql or "").lower()
