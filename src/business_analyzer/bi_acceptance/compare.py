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
    if comparison in {"ratio", "percentage"}:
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


def _answer_text(payload: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("text", "error"):
        value = payload.get(key)
        if isinstance(value, str):
            parts.append(value)
    presentation = payload.get("presentation")
    if isinstance(presentation, dict) and isinstance(presentation.get("answer"), str):
        parts.append(presentation["answer"])
    return "\n".join(parts).lower()


def _labeled_rows(rows: list[dict[str, Any]]) -> list[tuple[str, Decimal | None]]:
    labeled = []
    for row in rows:
        key = row.get("clave", row.get("Clave"))
        if key is None:
            continue
        labeled.append((str(key).strip().upper(), _cell(row, "valor")))
    return labeled


def judge(
    comparison: str,
    reference_rows: list[dict[str, Any]] | None,
    engine_payload: dict[str, Any] | None,
    *,
    expect_failure: str | None = None,
    expected_phrases: list[str] | None = None,
) -> dict[str, Any]:
    """Return a sanitized judgment. Numeric values stay out of `public`."""
    if engine_payload is None:
        return _public(False, comparison, "not_run")
    payload = engine_payload
    if payload.get("failure_kind") == "unexecuted":
        return _public(False, comparison, "not_run")
    if comparison in {"ambiguous", "unsupported", "unavailable"}:
        expected = expect_failure or (
            "missing" if comparison == "unavailable" else comparison
        )
        failure = payload.get("failure_kind")
        # A missing body is not a successful refusal of a different kind.
        passed = payload.get("ok") is False and failure == expected
        return _public(passed, comparison, "not_applicable" if passed else "mismatch")
    if payload.get("ok") is False or payload.get("type") == "error":
        return _public(False, comparison, "mismatch")
    if comparison == "exclusion_enforced":
        return _judge_exclusion(payload)
    if comparison == "text":
        blob = _answer_text(payload)
        phrases = [phrase.lower() for phrase in (expected_phrases or [])]
        passed = bool(phrases) and all(phrase in blob for phrase in phrases)
        return _public(passed, comparison, "not_applicable" if passed else "mismatch")
    rows = reference_rows or []
    if comparison == "grouped":
        return _judge_grouped(rows, _engine_rows(payload))
    if comparison == "ranking":
        return _judge_ranking(rows, _engine_rows(payload))
    if comparison == "member_set":
        return _judge_members(rows, _engine_rows(payload))
    if comparison == "zero":
        return _judge_zero(rows, payload)
    if comparison == "empty":
        engine_rows = _engine_rows(payload)
        passed = rows == [] and engine_rows == [] and payload.get("ok") is True
        return _public(passed, comparison, "within_tolerance" if passed else "mismatch")
    parts = reference_parts(comparison, rows)
    numbers = _engine_numbers(payload)
    if comparison in {"decimal_sum", "integer"}:
        ref = parts.get("valor")
        got = numbers[0] if len(numbers) == 1 else None
        passed = same(ref, got, integer=comparison == "integer")
        return _public(passed, comparison, "within_tolerance" if passed else "mismatch")
    if comparison in {"ratio", "percentage"}:
        return _judge_ratio(comparison, parts, numbers)
    if comparison == "pair":
        if len(numbers) != 2:
            return _public(False, comparison, "mismatch")
        passed = same(parts.get("valor_a"), numbers[0]) and same(
            parts.get("valor_b"), numbers[1]
        )
        return _public(passed, comparison, "within_tolerance" if passed else "mismatch")
    return _public(False, comparison, "mismatch")


def _engine_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("rows")
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, dict)]


def _judge_exclusion(payload: dict[str, Any]) -> dict[str, Any]:
    from business_analyzer.ai.bi_api import verify_canonical_document_exclusions

    sql = payload.get("sql")
    if isinstance(sql, str) and sql.strip():
        passed = verify_canonical_document_exclusions(sql)
        return _public(
            passed, "exclusion_enforced", "not_applicable" if passed else "mismatch"
        )
    blob = _answer_text(payload)
    passed = "exclu" in blob and all(
        code.lower() in blob for code in ("xy", "as", "ts", "yx", "isc")
    )
    return _public(
        passed, "exclusion_enforced", "not_applicable" if passed else "mismatch"
    )


def _judge_grouped(
    reference_rows: list[dict[str, Any]], engine_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    reference = dict(_labeled_rows(reference_rows))
    produced = dict(_labeled_rows(engine_rows))
    if not reference or set(reference) != set(produced):
        return _public(False, "grouped", "mismatch")
    passed = all(same(reference[key], produced[key]) for key in reference)
    return _public(passed, "grouped", "within_tolerance" if passed else "mismatch")


def _judge_ranking(
    reference_rows: list[dict[str, Any]], engine_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    reference = _labeled_rows(reference_rows)
    produced = _labeled_rows(engine_rows)
    if not reference or [item[0] for item in reference] != [
        item[0] for item in produced
    ]:
        return _public(False, "ranking", "mismatch")
    passed = all(same(left[1], right[1]) for left, right in zip(reference, produced))
    return _public(passed, "ranking", "within_tolerance" if passed else "mismatch")


def _judge_members(
    reference_rows: list[dict[str, Any]], engine_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    reference = {key for key, _value in _labeled_rows(reference_rows)}
    produced = {key for key, _value in _labeled_rows(engine_rows)}
    if not reference:
        reference = {
            str(row.get("clave", "")).strip().upper()
            for row in reference_rows
            if row.get("clave")
        }
        produced = {
            str(row.get("clave", "")).strip().upper()
            for row in engine_rows
            if row.get("clave")
        }
    passed = bool(reference) and reference == produced
    return _public(passed, "member_set", "within_tolerance" if passed else "mismatch")


def _judge_zero(
    reference_rows: list[dict[str, Any]], payload: dict[str, Any]
) -> dict[str, Any]:
    parts = reference_parts("decimal_sum", reference_rows)
    numbers = _engine_numbers(payload)
    ref = parts.get("valor")
    got = numbers[0] if len(numbers) == 1 else None
    passed = ref == Decimal(0) and got == Decimal(0)
    return _public(passed, "zero", "within_tolerance" if passed else "mismatch")


def _judge_ratio(
    comparison: str, parts: dict[str, Decimal | None], numbers: list[Decimal]
) -> dict[str, Any]:
    numer = parts.get("numerador")
    denom = parts.get("denominador")
    if numer is None or denom is None or denom == 0:
        return _public(False, comparison, "undefined")
    ref = numer / denom
    got = numbers[0] if len(numbers) == 1 else None
    if got is None:
        return _public(False, comparison, "mismatch")
    if comparison == "percentage" and abs(got - (ref * Decimal(100))) <= TOLERANCE:
        if abs(got - ref) > TOLERANCE:
            return _public(False, comparison, "percent_points")
    tolerance = Decimal("0.0001") if comparison == "percentage" else TOLERANCE
    passed = abs(ref - got) <= tolerance
    return _public(passed, comparison, "within_tolerance" if passed else "mismatch")


def _public(passed: bool, comparison: str, difference_class: str) -> dict[str, Any]:
    return {
        "passed": passed,
        "comparison": comparison,
        "difference_class": difference_class,
    }
