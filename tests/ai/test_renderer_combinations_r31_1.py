"""R31.1: adjacent renderer combinations preserve or refuse every feature."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from business_analyzer.ai import bi_api
from business_analyzer.ai.deterministic_sql import (
    deterministic_sql,
    route_deterministic,
)


@pytest.mark.parametrize(
    "question,expected",
    [
        (
            "Compara las ventas sin IVA de la sucursal FEF por marca de noviembre de 2024 contra noviembre de 2023.",
            ["GROUP BY marca", "DocumentosCodigo = 'FEF'", "valor_a", "valor_b"],
        ),
        (
            "Compara las ventas sin IVA de la categoría HERRAMIENTAS por marca entre FED y FET en noviembre de 2024.",
            [
                "GROUP BY marca",
                "UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) = 'HERRAMIENTAS'",
                "DocumentosCodigo IN ('FED', 'FET')",
            ],
        ),
        (
            "Compara las ventas sin IVA del producto A1 por marca entre FED y FET en noviembre de 2024.",
            ["GROUP BY marca", "ArticulosCodigo = 'A1'"],
        ),
        (
            "Compara las ventas sin IVA del proveedor P1 por marca entre FED y FET en noviembre de 2024.",
            ["GROUP BY marca", "COALESCE(proveedor, '')", "'P1'"],
        ),
        (
            "Promedio diario de ventas sin IVA de la sucursal FEF de cada mes de 2024",
            ["DocumentosCodigo = 'FEF'", "AVG(dias.total_dia)"],
        ),
        (
            "¿Cuántos productos tuvieron utilidad bruta negativa en la sucursal FED en noviembre de 2024?",
            ["DocumentosCodigo = 'FED'", "HAVING SUM(TotalSinIva - ValorCosto) < 0"],
        ),
        (
            "¿Cuántos clientes compraron en al menos dos documentos de la categoría CatA en noviembre de 2024?",
            ["categoria", "'CATA'", "HAVING COUNT(DISTINCT"],
        ),
    ],
)
def test_supported_combinations_preserve_every_qualifier(question, expected):
    sql = deterministic_sql(question)
    assert sql is not None, question
    for fragment in expected:
        assert fragment in sql, (question, fragment)


@pytest.mark.parametrize(
    "question",
    [
        "Top 5 marcas por ventas por mes de 2024",
        "Ventas por tipo de documento de la marca SIKA en noviembre de 2024",
        "Utilidad por tipo de documento en noviembre de 2024",
        "Compara productos con utilidad bruta negativa en noviembre de 2024",
        "Ventas del almacén FLO en J3System en diciembre de 2027",
    ],
)
def test_unsupported_combinations_refuse_without_sql(question):
    route = route_deterministic(question)
    assert route.kind == "refusal"
    assert route.sql is None


def test_unsupported_comparison_does_not_execute_sql():
    engine = MagicMock()
    engine.generate_sql.side_effect = AssertionError("must refuse before engine")
    result = bi_api.ask_nl(
        "Compara ventas por día de noviembre de 2024 contra noviembre de 2023.",
        vn=engine,
    )
    assert result["ok"] is False
    assert result["failure_kind"] in {"ambiguous", "unsupported"}
    assert engine.generate_sql.call_count == 0
    assert engine.db.execute_readonly_query.call_count == 0
