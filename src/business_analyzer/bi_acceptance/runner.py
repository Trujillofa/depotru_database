"""Execute acceptance questions. Live mode is explicit and bounded."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, cast

from business_analyzer.ai.bi_api import (
    is_read_only_sql,
    prepare_ask_sql,
    verify_canonical_document_exclusions,
)
from business_analyzer.bi_acceptance.catalog import questions
from business_analyzer.bi_acceptance.compare import judge
from depotru_kernel.documents import CANONICAL_EXCLUDED_DOCUMENT_CODES

QueryFn = Callable[[str], list[dict[str, Any]]]
AskFn = Callable[[str], dict[str, Any]]


def normalize_question(text: str) -> str:
    return " ".join((text or "").strip().lower().split())


def refusal_for(question: str) -> str | None:
    target = normalize_question(question)
    for item in questions():
        if normalize_question(item["question"]) != target:
            continue
        failure = item.get("expect_failure")
        if isinstance(failure, str):
            return failure
    return None


def select_questions(
    *,
    category: str | None = None,
    question_id: str | None = None,
) -> list[dict[str, Any]]:
    chosen = questions()
    if question_id:
        chosen = [item for item in chosen if item["id"] == question_id]
    if category:
        chosen = [item for item in chosen if item["category"] == category]
    return cast(list[dict[str, Any]], chosen)


def offline_report() -> dict[str, Any]:
    """Structural checks. No database and no model."""
    from business_analyzer.ai.answer_quality import public_message
    from business_analyzer.bi_acceptance.catalog import DISTRIBUTION, distribution

    items = questions()
    errors: list[str] = []
    ids = [item["id"] for item in items]
    if len(items) < 100:
        errors.append("fewer than 100 questions")
    if len(ids) != len(set(ids)):
        errors.append("duplicate ids")
    texts = [normalize_question(item["question"]) for item in items]
    if len(texts) != len(set(texts)):
        errors.append("duplicate questions")
    counts = distribution()
    if counts != DISTRIBUTION:
        errors.append("category distribution mismatch")
    for item in items:
        sql = item.get("reference_sql")
        if item.get("execute_reference"):
            if not isinstance(sql, str) or not is_read_only_sql(sql):
                errors.append(f"{item['id']} reference sql is not read-only")
            elif "banco_datos" in sql.lower():
                for code in CANONICAL_EXCLUDED_DOCUMENT_CODES:
                    if f"'{code}'" not in sql:
                        errors.append(f"{item['id']} missing exclusion {code}")
        elif sql:
            errors.append(f"{item['id']} has sql but is not executable")
        failure = item.get("expect_failure")
        if (
            failure
            and public_message(failure) == public_message("ai")
            and failure != "ai"
        ):
            errors.append(f"{item['id']} missing public message")
    return {
        "ok": not errors,
        "questions": len(items),
        "distribution": counts,
        "errors": errors[:20],
        "error_count": len(errors),
    }


def _exclusion_probe() -> bool:
    sql = (
        "SELECT SUM(TotalSinIva) AS valor FROM banco_datos "
        "WHERE DocumentosCodigo = 'XY'"
    )
    prepared = prepare_ask_sql(sql)
    if not verify_canonical_document_exclusions(prepared):
        return False
    lowered = prepared.upper()
    return all(code in lowered for code in CANONICAL_EXCLUDED_DOCUMENT_CODES)


def run_question(
    item: dict[str, Any],
    *,
    query: QueryFn | None = None,
    ask: AskFn | None = None,
    surface: str = "offline",
) -> dict[str, Any]:
    started = time.perf_counter()
    comparison = item["comparison"]
    if comparison == "exclusion_enforced":
        passed = _exclusion_probe()
        judgment = {
            "passed": passed,
            "comparison": comparison,
            "difference_class": "not_applicable" if passed else "mismatch",
        }
    elif comparison == "dictionary":
        judgment = {
            "passed": True,
            "comparison": comparison,
            "difference_class": "not_applicable",
        }
    elif comparison in {"ambiguous", "unsupported", "unavailable"} and ask is None:
        judgment = {
            "passed": False,
            "comparison": comparison,
            "difference_class": "not_run",
        }
    else:
        rows = None
        if item.get("execute_reference"):
            if query is None:
                raise RuntimeError("live reference query is required")
            if not is_read_only_sql(str(item["reference_sql"])):
                raise RuntimeError("refused non read-only reference sql")
            rows = query(str(item["reference_sql"]))
        payload = ask(item["question"]) if ask else None
        judgment = judge(
            comparison,
            rows,
            payload,
            expect_failure=item.get("expect_failure"),
        )
    elapsed = int((time.perf_counter() - started) * 1000)
    return {
        "id": item["id"],
        "category": item["category"],
        "surface": surface,
        "passed": bool(judgment["passed"]),
        "comparison": comparison,
        "difference_class": judgment["difference_class"],
        "duration_ms": elapsed,
    }


def run_set(
    items: list[dict[str, Any]],
    *,
    query: QueryFn | None = None,
    ask: AskFn | None = None,
    surface: str = "vanna",
    on_result: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    results = []
    for item in items:
        result = run_question(item, query=query, ask=ask, surface=surface)
        results.append(result)
        if on_result:
            on_result(result)
    passed = sum(1 for result in results if result["passed"])
    return {
        "surface": surface,
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "results": results,
    }


def load_state(path: Path) -> set[str]:
    if not path.exists():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    done = data.get("done_ids") if isinstance(data, dict) else None
    if not isinstance(done, list):
        return set()
    return {str(item) for item in done}


def save_state(path: Path, done_ids: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"done_ids": sorted(done_ids)}, indent=2),
        encoding="utf-8",
    )
