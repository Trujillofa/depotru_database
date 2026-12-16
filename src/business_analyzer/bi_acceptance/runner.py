"""Execute acceptance questions. Live mode is explicit and bounded."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any, Callable, cast

from business_analyzer.ai.bi_api import is_read_only_sql
from business_analyzer.bi_acceptance.catalog import questions
from business_analyzer.bi_acceptance.compare import judge
from depotru_kernel.documents import CANONICAL_EXCLUDED_DOCUMENT_CODES

QueryFn = Callable[[str], list[dict[str, Any]]]
AskFn = Callable[[str], dict[str, Any]]


def normalize_question(text: str) -> str:
    return " ".join((text or "").strip().lower().split())


def code_revision() -> str:
    """Hash the modules that decide an answer. Not a git SHA."""
    root = Path(__file__).resolve().parents[2]
    paths = (
        root / "business_analyzer/ai/capability.py",
        root / "business_analyzer/ai/bi_api.py",
        root / "business_analyzer/bi_acceptance/compare.py",
        root / "business_analyzer/bi_acceptance/runner.py",
    )
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.read_bytes())
    return digest.hexdigest()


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
        "live_accuracy": None,
    }


def _outcome(item: dict[str, Any], result: dict[str, Any]) -> str:
    if result.get("difference_class") == "not_run":
        return "unexecuted"
    comparison = item["comparison"]
    if result.get("passed") and comparison == "ambiguous":
        return "ambiguous"
    if result.get("passed") and comparison == "unsupported":
        return "unsupported"
    if result.get("passed") and comparison == "unavailable":
        return "unavailable"
    if result.get("passed"):
        return "supported"
    return "failed"


def run_question(
    item: dict[str, Any],
    *,
    query: QueryFn | None = None,
    ask: AskFn | None = None,
    surface: str = "offline",
) -> dict[str, Any]:
    """Judge one surface response. No internal probe can pass on its own."""
    started = time.perf_counter()
    comparison = str(item["comparison"])
    judgment: dict[str, Any] = {"passed": False, "difference_class": "failed"}
    if ask is None:
        judgment = {"passed": False, "difference_class": "not_run"}
    else:
        try:
            payload = ask(str(item["question"]))
        except TimeoutError:
            payload = {"ok": False, "failure_kind": "timeout"}
            judgment = {"passed": False, "difference_class": "timeout"}
            payload = None
        except Exception:
            judgment = {"passed": False, "difference_class": "failed"}
            payload = None
        else:
            rows = None
            if item.get("execute_reference"):
                if query is None or not is_read_only_sql(
                    str(item.get("reference_sql"))
                ):
                    judgment = {"passed": False, "difference_class": "not_run"}
                    payload = None
                else:
                    rows = query(str(item["reference_sql"]))
            if payload is not None:
                judgment = judge(
                    comparison,
                    rows,
                    payload,
                    expect_failure=item.get("expect_failure"),
                    expected_phrases=item.get("expected_phrases"),
                )
    elapsed = int((time.perf_counter() - started) * 1000)
    result = {
        "id": item["id"],
        "category": item["category"],
        "surface": surface,
        "passed": bool(judgment["passed"]),
        "comparison": comparison,
        "difference_class": judgment["difference_class"],
        "duration_ms": elapsed,
    }
    result["outcome"] = _outcome(item, result)
    return result


def summarize(results: list[dict[str, Any]], *, surface: str) -> dict[str, Any]:
    counts = {
        "supported": 0,
        "unsupported": 0,
        "ambiguous": 0,
        "unavailable": 0,
        "failed": 0,
        "unexecuted": 0,
    }
    for result in results:
        outcome = str(result.get("outcome") or "failed")
        if outcome not in counts:
            outcome = "failed"
        counts[outcome] += 1
    answered = counts["supported"] + counts["failed"]
    return {
        "surface": surface,
        "total": len(results),
        "supported": counts["supported"],
        "unsupported": counts["unsupported"],
        "ambiguous": counts["ambiguous"],
        "unavailable": counts["unavailable"],
        "failed": counts["failed"],
        "unexecuted": counts["unexecuted"],
        "accuracy_denominator": answered,
        "results": results,
    }


def run_set(
    items: list[dict[str, Any]],
    *,
    query: QueryFn | None = None,
    ask: AskFn | None = None,
    surface: str = "engine",
    on_result: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    results = []
    for item in items:
        result = run_question(item, query=query, ask=ask, surface=surface)
        results.append(result)
        if on_result:
            on_result(result)
    return summarize(results, surface=surface)
