"""Decimal comparison for BI acceptance. Does not coerce mismatches into passes."""

from __future__ import annotations

import math
import re
from decimal import Decimal
from typing import Any

from business_analyzer.core.row_limits import truncation_warning

TOLERANCE = Decimal("0.01")


def _finite(value: Decimal) -> Decimal | None:
    if not value.is_finite():
        return None
    return value


def _decimal(value: Any) -> Decimal | None:
    """Parse a number. Ambiguous strings such as ``1.234`` are rejected."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return _finite(value)
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return _finite(Decimal(str(value)))
    if isinstance(value, str):
        return _parse_decimal_text(value)
    return None


def _parse_decimal_text(value: str) -> Decimal | None:
    text = value.strip()
    if not text:
        return None
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()
    text = text.replace("\u00a0", " ").replace("COP", "").replace("cop", "")
    if text.startswith("$"):
        colombian = True
        text = text[1:].strip()
    else:
        colombian = False
    text = text.replace(" ", "")
    if text.startswith("-"):
        negative = not negative
        text = text[1:]
    elif text.startswith("+"):
        text = text[1:]
    if not text or not re.fullmatch(r"\d[\d.,]*", text):
        return None
    if colombian or ("," in text and "." in text) or text.count(".") > 1:
        if text.count(",") > 1:
            return None
        whole, _, frac = text.partition(",")
        groups = whole.split(".")
        if any(len(group) != 3 for group in groups[1:]):
            return None
        if not groups[0].isdigit() or any(not group.isdigit() for group in groups):
            return None
        if frac and (not frac.isdigit() or len(frac) > 2):
            return None
        token = "".join(groups) + (f".{frac}" if frac else "")
    elif "," in text:
        whole, frac = text.split(",", 1)
        if len(frac) == 3 and frac.isdigit():
            return None
        if not whole.isdigit() or not frac.isdigit():
            return None
        token = f"{whole}.{frac}"
    elif text.count(".") == 1:
        whole, frac = text.split(".", 1)
        if len(frac) == 3:
            return None
        if not whole.isdigit() or not frac.isdigit():
            return None
        token = f"{whole}.{frac}"
    else:
        token = text
    parsed = Decimal(token)
    if negative:
        parsed = -parsed
    return _finite(parsed)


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


_REFERENCE_COLUMNS = {
    "decimal_sum": ("valor",),
    "integer": ("valor",),
    "zero": ("valor",),
    "ratio": ("numerador", "denominador"),
    "percentage": ("numerador", "denominador"),
    "pair": ("valor_a", "valor_b"),
}

_ENGINE_SCALAR_COLUMNS = {
    "decimal_sum": ("valor",),
    "integer": ("valor",),
    "zero": ("valor",),
    "ratio": ("valor",),
    "percentage": ("valor",),
    "pair": ("valor_a", "valor_b"),
}


def _validated_reference_parts(
    comparison: str, rows: list[Any] | None
) -> tuple[dict[str, Decimal | None] | None, str | None]:
    """Validate the reference row shape before any NULL-to-zero normalization."""
    columns = _REFERENCE_COLUMNS.get(comparison)
    if columns is None:
        return None, "mismatch"
    if rows is None:
        return None, "not_run"
    if not isinstance(rows, list) or not rows:
        return None, "missing_reference"
    if len(rows) != 1:
        return None, "cardinality"
    row = rows[0]
    if not isinstance(row, dict):
        return None, "malformed"
    folded = {str(key).lower(): key for key in row}
    if len(folded) != len(row):
        return None, "malformed"
    expected = set(columns)
    if not expected.issubset(folded):
        return None, "missing_column"
    if set(folded) != expected:
        return None, "unexpected_column"
    parts: dict[str, Decimal | None] = {}
    for column in columns:
        raw = row[folded[column]]
        if raw is None:
            parts[column] = None
            continue
        parsed = _decimal(raw)
        if parsed is None:
            return None, "malformed"
        parts[column] = parsed
    return parts, None


def _validated_engine_parts(
    comparison: str, payload: dict[str, Any]
) -> tuple[dict[str, Decimal | None] | None, str | None]:
    columns = _ENGINE_SCALAR_COLUMNS.get(comparison)
    if columns is None:
        return None, "mismatch"
    raw_rows = payload.get("rows")
    if not isinstance(raw_rows, list):
        return None, "malformed"
    if not raw_rows:
        return None, "missing_row"
    if len(raw_rows) != 1:
        return None, "cardinality"
    row = raw_rows[0]
    if not isinstance(row, dict):
        return None, "malformed"
    folded = {str(key).lower(): key for key in row}
    if len(folded) != len(row):
        return None, "malformed"
    expected = set(columns)
    if not expected.issubset(folded):
        return None, "missing_column"
    if set(folded) != expected:
        return None, "unexpected_column"
    parts: dict[str, Decimal | None] = {}
    for column in columns:
        raw = row[folded[column]]
        if raw is None:
            if comparison in {"decimal_sum", "zero"} and column == "valor":
                parts[column] = None
                continue
            return None, "null_value"
        parsed = _decimal(raw)
        if parsed is None:
            return None, "malformed"
        parts[column] = parsed
    return parts, None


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


def _labeled_rows(
    rows: list[Any],
) -> tuple[list[tuple[str, Decimal | None]], str | None]:
    """Return labeled rows, or an error when a row is malformed or repeated."""
    labeled: list[tuple[str, Decimal | None]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            return [], "malformed"
        folded = {str(name).lower(): name for name in row}
        if len(folded) != len(row):
            return [], "malformed"
        if "clave" not in folded or "valor" not in folded:
            return [], "missing_column"
        if set(folded) - {"clave", "valor", "nombre"}:
            return [], "unexpected_column"
        if "nombre" in folded:
            display = row[folded["nombre"]]
            if display is not None and not isinstance(display, str):
                return [], "malformed"
        key = row[folded["clave"]]
        if key is None:
            return [], "missing_column"
        raw_value = row[folded["valor"]]
        if raw_value is None:
            return [], "null_value"
        parsed = _decimal(raw_value)
        if parsed is None:
            return [], "malformed"
        label = str(key).strip().upper()
        if label in seen:
            return [], "duplicate"
        seen.add(label)
        labeled.append((label, parsed))
    return labeled, None


def _labeled_pair_rows(
    rows: list[Any],
) -> tuple[list[tuple[str, Decimal, Decimal]], str | None]:
    labeled: list[tuple[str, Decimal, Decimal]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            return [], "malformed"
        folded = {str(name).lower(): name for name in row}
        if len(folded) != len(row):
            return [], "malformed"
        expected = {"clave", "valor_a", "valor_b"}
        if not expected.issubset(folded):
            return [], "missing_column"
        if set(folded) - expected - {"nombre"}:
            return [], "unexpected_column"
        if "nombre" in folded:
            display = row[folded["nombre"]]
            if display is not None and not isinstance(display, str):
                return [], "malformed"
        key = row[folded["clave"]]
        if key is None:
            return [], "missing_column"
        raw_a = row[folded["valor_a"]]
        raw_b = row[folded["valor_b"]]
        if raw_a is None or raw_b is None:
            return [], "null_value"
        parsed_a = _decimal(raw_a)
        parsed_b = _decimal(raw_b)
        if parsed_a is None or parsed_b is None:
            return [], "malformed"
        label = str(key).strip().upper()
        if label in seen:
            return [], "duplicate"
        seen.add(label)
        labeled.append((label, parsed_a, parsed_b))
    return labeled, None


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
    if comparison == "grouped_pair":
        return _judge_grouped_pair(reference_rows, _engine_rows(payload))
    if comparison == "truncated_grouped_pair":
        return _judge_truncated_grouped_pair(reference_rows, payload)
    if comparison == "zero":
        return _judge_zero(reference_rows, payload)
    if comparison == "empty":
        engine_rows = _engine_rows(payload)
        passed = rows == [] and engine_rows == [] and payload.get("ok") is True
        return _public(passed, comparison, "within_tolerance" if passed else "mismatch")
    parts, reference_error = _validated_reference_parts(comparison, reference_rows)
    if reference_error is not None:
        return _public(False, comparison, reference_error)
    assert parts is not None
    engine_parts, engine_error = _validated_engine_parts(comparison, payload)
    if engine_error is not None:
        return _public(False, comparison, engine_error)
    assert engine_parts is not None
    if comparison in {"decimal_sum", "integer"}:
        ref = parts.get("valor")
        got = engine_parts.get("valor")
        # SQL SUM over no matching rows is NULL; only a present `valor` cell
        # with NULL is normalized, never a missing or malformed response row.
        if ref is None and comparison == "decimal_sum":
            ref = Decimal(0)
        if got is None and comparison == "decimal_sum":
            got = Decimal(0)
        passed = same(ref, got, integer=comparison == "integer")
        return _public(passed, comparison, "within_tolerance" if passed else "mismatch")
    if comparison in {"ratio", "percentage"}:
        got = engine_parts.get("valor")
        if got is None:
            return _public(False, comparison, "mismatch")
        return _judge_ratio(comparison, parts, [got])
    if comparison == "pair":
        passed = same(parts.get("valor_a"), engine_parts.get("valor_a")) and same(
            parts.get("valor_b"), engine_parts.get("valor_b")
        )
        return _public(passed, comparison, "within_tolerance" if passed else "mismatch")
    return _public(False, comparison, "mismatch")


def _engine_rows(payload: dict[str, Any]) -> list[Any]:
    raw = payload.get("rows")
    return raw if isinstance(raw, list) else []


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
    reference, reference_error = _labeled_rows(reference_rows)
    produced, produced_error = _labeled_rows(engine_rows)
    if reference_error or produced_error:
        return _public(
            False, "grouped", produced_error or reference_error or "mismatch"
        )
    if len(reference) != len(produced):
        return _public(False, "grouped", "cardinality")
    reference_map = dict(reference)
    produced_map = dict(produced)
    if set(reference_map) != set(produced_map):
        return _public(False, "grouped", "mismatch")
    passed = all(same(reference_map[key], produced_map[key]) for key in reference_map)
    return _public(passed, "grouped", "within_tolerance" if passed else "mismatch")


def _canonical_truncation_warnings(*, limit: int, total: int) -> set[str]:
    return {
        truncation_warning(),
        truncation_warning(limit=limit),
        truncation_warning(limit=limit, total=total),
    }


def _exact_int(value: Any, expected: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value == expected


def _presentation_truncation_valid(
    presentation: dict[str, Any], *, limit: int, total: int
) -> bool:
    if presentation.get("truncated") is not True:
        return False
    if not _exact_int(presentation.get("row_limit"), limit):
        return False
    row_count = presentation.get("row_count")
    if row_count is not None and not _exact_int(row_count, limit):
        return False
    reported_total = presentation.get("total_row_count")
    if reported_total is not None and not _exact_int(reported_total, total):
        return False
    notes = presentation.get("limitations")
    if not isinstance(notes, list):
        return False
    allowed = _canonical_truncation_warnings(limit=limit, total=total)
    truncation_notes = []
    for note in notes:
        if not isinstance(note, str):
            return False
        if "trunc" in note.casefold():
            truncation_notes.append(note)
    return bool(truncation_notes) and all(note in allowed for note in truncation_notes)


def _truncation_warning_present(
    payload: dict[str, Any], *, limit: int, total: int
) -> bool:
    has_warning = False
    presentation = payload.get("presentation")
    if presentation is not None:
        if not isinstance(presentation, dict):
            return False
        if not _presentation_truncation_valid(presentation, limit=limit, total=total):
            return False
        has_warning = True
    if "warning" in payload:
        warning = payload.get("warning")
        allowed = _canonical_truncation_warnings(limit=limit, total=total)
        if not isinstance(warning, str) or warning not in allowed:
            return False
        has_warning = True
    return has_warning


def _judge_truncated_grouped_pair(
    reference_rows: list[dict[str, Any]] | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Verify an intentionally truncated grouped comparison.

    The returned prefix must match the independent reference row-for-row, the
    cap must be reached without pretending the result is complete, and the
    surface must disclose truncation to the user.
    """
    if reference_rows is None:
        return _public(False, "truncated_grouped_pair", "not_run")
    reference, reference_error = _labeled_pair_rows(reference_rows)
    produced, produced_error = _labeled_pair_rows(_engine_rows(payload))
    if reference_error or produced_error:
        return _public(
            False,
            "truncated_grouped_pair",
            produced_error or reference_error or "mismatch",
        )
    if payload.get("ok") is not True or payload.get("type") == "error":
        return _public(False, "truncated_grouped_pair", "mismatch")
    if payload.get("truncated") is not True:
        return _public(False, "truncated_grouped_pair", "not_truncated")
    limit = payload.get("row_limit")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        return _public(False, "truncated_grouped_pair", "malformed")
    returned = payload.get("row_count")
    if not isinstance(returned, int) or isinstance(returned, bool):
        return _public(False, "truncated_grouped_pair", "malformed")
    if returned != limit or len(produced) != limit:
        return _public(False, "truncated_grouped_pair", "cardinality")
    returned_field = payload.get("returned_row_count")
    if returned_field is not None:
        if not isinstance(returned_field, int) or isinstance(returned_field, bool):
            return _public(False, "truncated_grouped_pair", "malformed")
        if returned_field != returned:
            return _public(False, "truncated_grouped_pair", "cardinality")
    if len(reference) <= limit:
        return _public(False, "truncated_grouped_pair", "not_truncated")
    total = payload.get("total_row_count")
    if total is not None:
        if not isinstance(total, int) or isinstance(total, bool) or total <= limit:
            return _public(False, "truncated_grouped_pair", "malformed")
        if total != len(reference):
            return _public(False, "truncated_grouped_pair", "cardinality")
    if not _truncation_warning_present(payload, limit=limit, total=len(reference)):
        return _public(False, "truncated_grouped_pair", "missing_warning")
    for index in range(limit):
        ref_key, ref_a, ref_b = reference[index]
        got_key, got_a, got_b = produced[index]
        if got_key != ref_key:
            return _public(False, "truncated_grouped_pair", "order")
        if not (same(ref_a, got_a) and same(ref_b, got_b)):
            return _public(False, "truncated_grouped_pair", "mismatch")
    return _public(True, "truncated_grouped_pair", "within_tolerance")


def _judge_grouped_pair(
    reference_rows: list[dict[str, Any]] | None,
    engine_rows: list[Any],
) -> dict[str, Any]:
    if reference_rows is None:
        return _public(False, "grouped_pair", "not_run")
    reference, reference_error = _labeled_pair_rows(reference_rows)
    produced, produced_error = _labeled_pair_rows(engine_rows)
    if reference_error or produced_error:
        return _public(
            False, "grouped_pair", produced_error or reference_error or "mismatch"
        )
    if len(reference) != len(produced):
        return _public(False, "grouped_pair", "cardinality")
    reference_map = {key: (a, b) for key, a, b in reference}
    produced_map = {key: (a, b) for key, a, b in produced}
    if set(reference_map) != set(produced_map):
        return _public(False, "grouped_pair", "mismatch")
    passed = all(
        same(reference_map[key][0], produced_map[key][0])
        and same(reference_map[key][1], produced_map[key][1])
        for key in reference_map
    )
    return _public(passed, "grouped_pair", "within_tolerance" if passed else "mismatch")


def _judge_ranking(
    reference_rows: list[dict[str, Any]], engine_rows: list[Any]
) -> dict[str, Any]:
    """Order is significant. Equal values tie-break by clave ascending."""
    reference, reference_error = _labeled_rows(reference_rows)
    produced, produced_error = _labeled_rows(engine_rows)
    if reference_error or produced_error:
        return _public(
            False, "ranking", produced_error or reference_error or "mismatch"
        )
    if len(reference) != len(produced) or not reference:
        return _public(False, "ranking", "cardinality")
    # Ties in the reference query are ordered by clave ascending.
    # The engine must return that same sequence, not a re-sorted set.
    if [item[0] for item in reference] != [item[0] for item in produced]:
        return _public(False, "ranking", "order")
    for earlier, later in zip(produced, produced[1:]):
        if earlier[1] == later[1] and earlier[0] > later[0]:
            return _public(False, "ranking", "tie_order")
    passed = all(same(left[1], right[1]) for left, right in zip(reference, produced))
    return _public(passed, "ranking", "within_tolerance" if passed else "mismatch")


def _judge_members(
    reference_rows: list[dict[str, Any]], engine_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    reference, reference_error = _member_keys(reference_rows)
    produced, produced_error = _member_keys(engine_rows)
    if reference_error or produced_error:
        return _public(
            False, "member_set", produced_error or reference_error or "mismatch"
        )
    passed = bool(reference) and sorted(reference) == sorted(produced)
    return _public(passed, "member_set", "within_tolerance" if passed else "mismatch")


def _member_keys(rows: list[Any]) -> tuple[list[str], str | None]:
    keys: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            return [], "malformed"
        folded = {str(name).lower(): name for name in row}
        if len(folded) != len(row):
            return [], "malformed"
        if "clave" not in folded:
            return [], "missing_column"
        if set(folded) != {"clave"}:
            return [], "unexpected_column"
        key = row[folded["clave"]]
        if key is None:
            return [], "missing_column"
        label = str(key).strip().upper()
        if label in seen:
            return [], "duplicate"
        seen.add(label)
        keys.append(label)
    return keys, None


def _judge_zero(
    reference_rows: list[dict[str, Any]] | None, payload: dict[str, Any]
) -> dict[str, Any]:
    parts, reference_error = _validated_reference_parts("zero", reference_rows)
    if reference_error is not None:
        return _public(False, "zero", reference_error)
    assert parts is not None
    engine_parts, engine_error = _validated_engine_parts("zero", payload)
    if engine_error is not None:
        return _public(False, "zero", engine_error)
    assert engine_parts is not None
    ref = parts.get("valor")
    # A present NULL `valor` cell from SQL SUM can represent an empty sum.
    if ref is None:
        ref = Decimal(0)
    got = engine_parts.get("valor")
    if got is None:
        got = Decimal(0)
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
