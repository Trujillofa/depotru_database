"""R31.1: scalar response validation rejects malformed shapes and aliases."""

from __future__ import annotations

import pytest

from business_analyzer.bi_acceptance.compare import judge

ZERO_REF = [{"valor": 0}]
NULL_REF = [{"valor": None}]


@pytest.mark.parametrize(
    "payload_rows,expected",
    [
        ([{"valor": 0}], True),
        ([{"valor": 0.00}], True),
        ([{"valor": None}], True),
        ([], False),
        ([{}], False),
        ([{"valor": None, "extra": "bad"}], False),
        ([{"valor": None, "otro": 999}], False),
        ([{"valor": 0, "extra": "bad"}], False),
        ([{"valor": None}, {"valor": None}], False),
        ([{"valor": None}, None], False),
        ([{"other": 0}], False),
        ([{"valor": False}], False),
        ([{"valor": "invalid"}], False),
        ([{"valor": 0, "VALOR": 0}], False),
        ([{"valor": float("nan")}], False),
        ([{"valor": float("inf")}], False),
    ],
)
def test_zero_scalar_shape_contract(payload_rows, expected):
    result = judge("zero", ZERO_REF, {"ok": True, "rows": payload_rows})
    assert result["passed"] is expected


@pytest.mark.parametrize(
    "payload_rows,expected",
    [
        ([{"valor": 10}], True),
        ([{"valor": "10.00"}], True),
        ([{"valor": None}], True),
        ([{"valor": None, "extra": "bad"}], False),
        ([{"valor": 10, "extra": "bad"}], False),
        ([{"valor": 10}, {"valor": 10}], False),
        ([{"valor": "bad"}], False),
        ([{"valor": True}], False),
        ([{"valor": 10, "VALOR": 10}], False),
    ],
)
def test_decimal_sum_scalar_shape_contract(payload_rows, expected):
    reference = (
        NULL_REF
        if payload_rows and payload_rows[0].get("valor") is None
        else [{"valor": 10}]
    )
    result = judge("decimal_sum", reference, {"ok": True, "rows": payload_rows})
    assert result["passed"] is expected


@pytest.mark.parametrize(
    "payload_rows,expected",
    [
        ([{"valor": 3}], True),
        ([{"valor": None}], False),
        ([{"valor": 0, "extra": "bad"}], False),
        ([{"valor": "3.0"}], True),
        ([{"valor": []}], False),
    ],
)
def test_integer_scalar_rejects_null_and_extra_columns(payload_rows, expected):
    result = judge("integer", [{"valor": 3}], {"ok": True, "rows": payload_rows})
    assert result["passed"] is expected


def test_ratio_and_percentage_reject_extra_columns_and_nulls():
    reference = [{"numerador": 1, "denominador": 2}]
    assert (
        judge("percentage", reference, {"ok": True, "rows": [{"valor": 0.5}]})["passed"]
        is True
    )
    assert (
        judge(
            "percentage",
            reference,
            {"ok": True, "rows": [{"valor": 0.5, "extra": 1}]},
        )["passed"]
        is False
    )
    assert (
        judge(
            "percentage",
            reference,
            {"ok": True, "rows": [{"valor": None}]},
        )["passed"]
        is False
    )


def test_pair_rejects_extra_missing_and_duplicate_case_aliases():
    reference = [{"valor_a": 1, "valor_b": 2}]
    assert (
        judge(
            "pair",
            reference,
            {"ok": True, "rows": [{"valor_a": 1, "valor_b": 2}]},
        )["passed"]
        is True
    )
    for row in (
        {"valor_a": 1},
        {"valor_a": 1, "valor_b": 2, "extra": "bad"},
        {"valor_a": 1, "valor_b": 2, "VALOR_A": 1},
        {"valor_a": None, "valor_b": 2},
    ):
        assert judge("pair", reference, {"ok": True, "rows": [row]})["passed"] is False


def test_grouped_comparison_accepts_identity_values_and_names():
    reference = [
        {"clave": "SIKA", "valor_a": 100, "valor_b": 80},
        {"clave": "CEMEX", "valor_a": 50, "valor_b": 60},
    ]
    engine_rows = [
        {"clave": "SIKA", "nombre": "SIKA", "valor_a": 100.0, "valor_b": 80.0},
        {"clave": "CEMEX", "nombre": "CEMEX", "valor_a": 50.0, "valor_b": 60.0},
    ]
    result = judge("grouped_pair", reference, {"ok": True, "rows": engine_rows})
    assert result["passed"] is True


@pytest.mark.parametrize(
    "rows",
    [
        [{"clave": "SIKA", "valor_a": 100}],
        [{"clave": "SIKA", "valor_a": 100, "valor_b": 80, "extra": "bad"}],
        [
            {"clave": "SIKA", "valor_a": 100, "valor_b": 80},
            {"clave": "SIKA", "valor_a": 100, "valor_b": 80},
        ],
        [{"clave": "SIKA", "valor_a": None, "valor_b": 80}],
        [{"clave": "SIKA", "valor_a": "bad", "valor_b": 80}],
        ["not-a-row"],
    ],
)
def test_grouped_comparison_rejects_malformed_rows(rows):
    result = judge(
        "grouped_pair",
        [{"clave": "SIKA", "valor_a": 100, "valor_b": 80}],
        {"ok": True, "rows": rows},
    )
    assert result["passed"] is False


def test_grouped_rows_reject_unexpected_and_duplicate_columns():
    reference = [{"clave": "A", "valor": 1}]
    good = judge(
        "grouped",
        reference,
        {"ok": True, "rows": [{"clave": "A", "valor": 1, "nombre": "A"}]},
    )
    assert good["passed"] is True
    extra = judge(
        "grouped",
        reference,
        {"ok": True, "rows": [{"clave": "A", "valor": 1, "extra": "bad"}]},
    )
    assert extra["passed"] is False
    alias = judge(
        "grouped",
        reference,
        {"ok": True, "rows": [{"clave": "A", "valor": 1, "VALOR": 1}]},
    )
    assert alias["passed"] is False
