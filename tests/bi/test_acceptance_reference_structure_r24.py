"""Malformed references must fail before NULL-to-zero normalization."""

import pytest

from business_analyzer.bi_acceptance.compare import judge


@pytest.mark.parametrize(
    "reference_rows",
    [
        [],
        None,
        [{"valor": "bad"}],
        [{"other": 123}],
        [{"valor": 0}, {"valor": 0}],
        [{"valor": None, "extra": 1}],
        [{"Valor": 0, "valor": 0}],
    ],
)
@pytest.mark.parametrize("comparison", ["decimal_sum", "zero"])
def test_malformed_or_missing_reference_cannot_normalize_to_zero(
    comparison, reference_rows
):
    judgment = judge(
        comparison,
        reference_rows,
        {"ok": True, "rows": [{"valor": "0"}]},
    )
    assert judgment["passed"] is False


def test_present_null_scalar_is_still_accepted_as_empty_sum():
    judgment = judge(
        "decimal_sum",
        [{"valor": None}],
        {"ok": True, "rows": [{"valor": "0"}]},
    )
    assert judgment["passed"] is True


def test_integer_null_reference_is_not_normalized_to_zero():
    judgment = judge(
        "integer",
        [{"valor": None}],
        {"ok": True, "rows": [{"valor": "0"}]},
    )
    assert judgment["passed"] is False


@pytest.mark.parametrize(
    "comparison,reference_rows",
    [
        ("pair", [{"valor_a": 1}]),
        ("pair", [{"valor_a": 1, "valor_b": "bad"}]),
        ("pair", []),
        ("percentage", [{"numerador": 1}]),
        ("percentage", [{"numerador": "bad", "denominador": 2}]),
        ("ratio", [{"numerador": 1, "denominador": None, "extra": 2}]),
    ],
)
def test_other_scalar_reference_shapes_are_validated(comparison, reference_rows):
    judgment = judge(
        comparison,
        reference_rows,
        {"ok": True, "rows": [{"valor": "0"}]},
    )
    assert judgment["passed"] is False
