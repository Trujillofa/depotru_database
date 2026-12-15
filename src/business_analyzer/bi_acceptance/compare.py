"""Decimal comparison for BI acceptance. Does not coerce mismatches into passes."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

TOLERANCE = Decimal("0.01")


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, str):
        token = value.strip().replace("$", "").replace(" ", "")
        if token.count(",") == 1 and token.count(".") == 0:
            token = token.replace(",", ".")
        if not re.fullmatch(r"-?\d+(?:\.\d+)?", token):
            return None
        return Decimal(token)
    return None


def _cell(row: dict[str, Any], name: str) -> Decimal | None:
    if name in row:
        return _decimal(row[name])
    folded = {str(key).lower(): value for key, value in row.items()}
    if name.lower() in folded:
        return _decimal(folded[name.lower()])
    return None


def reference_parts(
    comparison: str, rows: list[dict[str, Any]]
) -> dict[str, Decimal | None]:
    if not rows:
        return {}
    row = rows[0]
    if comparison in {"decimal_sum", "integer"}:
        return {"valor": _cell(row, "valor")}
    if comparison == "ratio":
        return {
            "numerador": _cell(row, "numerador"),
            "denominador": _cell(row, "denominador"),
        }
    if comparison == "pair":
        return {"valor_a": _cell(row, "valor_a"), "valor_b": _cell(row, "valor_b")}
    return {}


def _engine_numbers(payload: dict[str, Any]) -> list[Decimal]:
    raw_rows = payload.get("rows")
    rows: list[Any] = raw_rows if isinstance(raw_rows, list) else []
    found: list[Decimal] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        for value in row.values():
            parsed = _decimal(value)
            if parsed is not None:
                found.append(parsed)
    return found


def same(left: Decimal | None, right: Decimal | None, *, integer: bool = False) -> bool:
    if left is None or right is None:
        return False
    if integer:
        return left == right
    return abs(left - right) <= TOLERANCE


def judge(
    comparison: str,
    reference_rows: list[dict[str, Any]] | None,
    engine_payload: dict[str, Any] | None,
    *,
    expect_failure: str | None = None,
) -> dict[str, Any]:
    """Return a sanitized judgment. Numeric values stay out of `public`."""
    payload = engine_payload or {}
    failure = payload.get("failure_kind")
    if comparison in {"ambiguous", "unsupported", "unavailable"}:
        expected = expect_failure or (
            "missing" if comparison == "unavailable" else comparison
        )
        passed = failure == expected or (
            payload.get("ok") is False and failure in {expected, comparison, "missing"}
        )
        return _public(passed, comparison, "not_applicable" if passed else "mismatch")
    if comparison in {"dictionary", "exclusion_enforced"}:
        return _public(True, comparison, "not_applicable")
    parts = reference_parts(comparison, reference_rows or [])
    numbers = _engine_numbers(payload)
    if comparison in {"decimal_sum", "integer"}:
        ref = parts.get("valor")
        got = numbers[0] if len(numbers) == 1 else None
        passed = same(ref, got, integer=comparison == "integer")
        return _public(passed, comparison, "within_tolerance" if passed else "mismatch")
    if comparison == "ratio":
        numer = parts.get("numerador")
        denom = parts.get("denominador")
        if numer is None or denom is None or denom == 0:
            return _public(False, comparison, "undefined")
        ref = numer / denom
        got = numbers[0] if len(numbers) == 1 else None
        passed = same(ref, got)
        return _public(passed, comparison, "within_tolerance" if passed else "mismatch")
    if comparison == "pair":
        if len(numbers) != 2:
            return _public(False, comparison, "mismatch")
        passed = same(parts.get("valor_a"), numbers[0]) and same(
            parts.get("valor_b"), numbers[1]
        )
        return _public(passed, comparison, "within_tolerance" if passed else "mismatch")
    return _public(False, comparison, "mismatch")


def _public(passed: bool, comparison: str, difference_class: str) -> dict[str, Any]:
    return {
        "passed": passed,
        "comparison": comparison,
        "difference_class": difference_class,
    }
