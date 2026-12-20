"""Execute acceptance questions. Live mode is explicit and bounded."""

from __future__ import annotations

import contextvars
import hashlib
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, cast

from business_analyzer.ai.bi_api import is_read_only_sql
from business_analyzer.ai.bi_deadline import overall_deadline, remaining_seconds
from business_analyzer.bi_acceptance.catalog import questions
from business_analyzer.bi_acceptance.compare import judge
from depotru_kernel.documents import CANONICAL_EXCLUDED_DOCUMENT_CODES

QueryFn = Callable[[str], list[dict[str, Any]]]
AskFn = Callable[..., dict[str, Any]]
_REFUSAL_COMPARISONS = {"unsupported", "ambiguous", "unavailable"}
_TRUNCATED_COMPARISONS = {"truncated_grouped_pair"}
_QUOTA_CODES = {"quota", "billing"}


def normalize_question(text: str) -> str:
    return " ".join((text or "").strip().lower().split())


def code_revision() -> str:
    """Hash the modules that decide an answer. Not a git SHA."""
    root = Path(__file__).resolve().parents[2]
    paths = (
        root / "business_analyzer/ai/capability.py",
        root / "business_analyzer/ai/bi_api.py",
        root / "business_analyzer/ai/deterministic_sql.py",
        root / "business_analyzer/ai/query_semantics.py",
        root / "business_analyzer/ai/sql_runtime.py",
        root / "business_analyzer/ai/flask_app.py",
        root / "business_analyzer/ai/formatting.py",
        root / "business_analyzer/ai/charts.py",
        root / "business_analyzer/core/row_limits.py",
        root / "business_analyzer/bi_acceptance/compare.py",
        root / "business_analyzer/bi_acceptance/runner.py",
        root / "business_analyzer/bi_acceptance/surfaces.py",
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
    for name, minimum in DISTRIBUTION.items():
        if counts.get(name, 0) < minimum:
            errors.append(f"category {name} below minimum")
    if set(counts) - set(DISTRIBUTION):
        errors.append("unknown category")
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
        "business_accuracy": None,
    }


def _bounded_call(fn: Callable[[], Any]) -> Any:
    """Run ``fn`` only while the shared deadline still has time left."""
    left = remaining_seconds()
    if left is not None and left <= 0:
        raise TimeoutError
    if left is None:
        return fn()
    box: dict[str, Any] = {}
    done = threading.Event()

    def run() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc
        finally:
            done.set()

    context = contextvars.copy_context()
    threading.Thread(
        target=lambda: context.run(run), name="bi-accept-ref", daemon=True
    ).start()
    if not done.wait(left):
        raise TimeoutError
    after = remaining_seconds()
    if after is not None and after <= 0:
        raise TimeoutError
    if "error" in box:
        raise box["error"]
    return box.get("value")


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
    answer_failure_kind: str | None = None
    provider_failure: str | None = None
    raw_timeout = item.get("timeout_s")
    if raw_timeout is None:
        raw_timeout = os.getenv("BI_ACCEPTANCE_QUESTION_TIMEOUT", "60")
    try:
        deadline_s = float(raw_timeout)
    except (TypeError, ValueError):
        deadline_s = 60.0
    if ask is None:
        judgment = {"passed": False, "difference_class": "not_run"}
    else:
        with overall_deadline(deadline_s):
            try:
                if comparison in _TRUNCATED_COMPARISONS:
                    payload = ask(str(item["question"]), allow_truncated=True)
                else:
                    payload = ask(str(item["question"]))
            except TimeoutError:
                judgment = {"passed": False, "difference_class": "timeout"}
            except Exception:
                judgment = {"passed": False, "difference_class": "failed"}
            else:
                answer: dict[str, Any] | None = payload
                kind = answer.get("failure_kind") if isinstance(answer, dict) else None
                if isinstance(kind, str):
                    answer_failure_kind = kind
                raw_provider_failure = (
                    answer.get("provider_failure") if isinstance(answer, dict) else None
                )
                if isinstance(raw_provider_failure, str):
                    provider_failure = raw_provider_failure
                if kind == "unexecuted":
                    judgment = {"passed": False, "difference_class": "not_run"}
                    answer = None
                elif kind == "timeout":
                    judgment = {"passed": False, "difference_class": "timeout"}
                    answer = None
                elif kind == "auth":
                    judgment = {"passed": False, "difference_class": "auth"}
                    answer = None
                left = remaining_seconds()
                if answer is not None and left is not None and left <= 0:
                    judgment = {"passed": False, "difference_class": "timeout"}
                    answer = None
                rows = None
                if answer is not None and item.get("execute_reference"):
                    if query is None or not is_read_only_sql(
                        str(item.get("reference_sql"))
                    ):
                        judgment = {"passed": False, "difference_class": "not_run"}
                        answer = None
                    else:
                        try:
                            reference_sql = str(item["reference_sql"])
                            rows = _bounded_call(lambda: query(reference_sql))
                        except TimeoutError:
                            judgment = {
                                "passed": False,
                                "difference_class": "timeout",
                            }
                            answer = None
                        except Exception:
                            judgment = {
                                "passed": False,
                                "difference_class": "reference_failure",
                            }
                            answer = None
                left_after = remaining_seconds()
                if answer is not None and left_after is not None and left_after <= 0:
                    judgment = {"passed": False, "difference_class": "timeout"}
                    answer = None
                if answer is not None:
                    judgment = judge(
                        comparison,
                        rows,
                        answer,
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
        "failure_kind": answer_failure_kind,
        "provider_failure": provider_failure,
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
    expected_answers = 0
    expected_refusals = 0
    failed_answers = 0
    failed_refusals = 0
    unexecuted_answers = 0
    unexecuted_refusals = 0
    for result in results:
        outcome = str(result.get("outcome") or "failed")
        if outcome not in counts:
            outcome = "failed"
        counts[outcome] += 1
        is_refusal = result.get("comparison") in _REFUSAL_COMPARISONS
        if is_refusal:
            expected_refusals += 1
            if outcome == "failed":
                failed_refusals += 1
            elif outcome == "unexecuted":
                unexecuted_refusals += 1
        else:
            expected_answers += 1
            if outcome == "failed":
                failed_answers += 1
            elif outcome == "unexecuted":
                unexecuted_answers += 1
    correct_refusals = (
        counts["unsupported"] + counts["ambiguous"] + counts["unavailable"]
    )
    answer_accuracy = None
    if expected_answers:
        answer_accuracy = counts["supported"] / expected_answers
    refusal_accuracy = None
    if expected_refusals:
        refusal_accuracy = correct_refusals / expected_refusals
    overall_accuracy = None
    if results:
        overall_accuracy = (counts["supported"] + correct_refusals) / len(results)
    coverage = None
    if results:
        coverage = (len(results) - counts["unexecuted"]) / len(results)
    return {
        "surface": surface,
        "total": len(results),
        "supported": counts["supported"],
        "correct_supported": counts["supported"],
        "incorrect_supported": failed_answers,
        "unsupported": counts["unsupported"],
        "ambiguous": counts["ambiguous"],
        "unavailable": counts["unavailable"],
        "correct_refusals": correct_refusals,
        "failed": counts["failed"],
        "failed_answers": failed_answers,
        "failed_refusals": failed_refusals,
        "unexecuted": counts["unexecuted"],
        "unexecuted_answers": unexecuted_answers,
        "unexecuted_refusals": unexecuted_refusals,
        "expected_answers": expected_answers,
        "expected_refusals": expected_refusals,
        "accuracy_denominator": expected_answers,
        "answer_accuracy": answer_accuracy,
        "refusal_accuracy": refusal_accuracy,
        "overall_accuracy": overall_accuracy,
        "supported_numerical_accuracy": answer_accuracy,
        "capability_coverage": coverage,
        "business_accuracy": overall_accuracy,
        "results": results,
    }


def combine_results(
    items: list[dict[str, Any]],
    fresh: list[dict[str, Any]],
    reused: list[dict[str, Any]],
    *,
    surface: str,
) -> dict[str, Any]:
    """Build the full summary from new attempts and reused successes."""
    by_id = {str(item["id"]): item for item in fresh}
    for item in reused:
        by_id.setdefault(str(item["id"]), item)
    ordered: list[dict[str, Any]] = []
    for item in items:
        found = by_id.get(str(item["id"]))
        if found is None:
            ordered.append(
                {
                    "id": item["id"],
                    "category": item.get("category"),
                    "surface": surface,
                    "passed": False,
                    "comparison": item.get("comparison"),
                    "difference_class": "not_run",
                    "outcome": "unexecuted",
                }
            )
        else:
            ordered.append(found)
    return summarize(ordered, surface=surface)


def _is_quota_failure(result: dict[str, Any]) -> bool:
    return (
        result.get("failure_kind") == "ai"
        and result.get("provider_failure") in _QUOTA_CODES
    )


def run_set(
    items: list[dict[str, Any]],
    *,
    query: QueryFn | None = None,
    ask: AskFn | None = None,
    surface: str = "engine",
    on_result: Callable[[dict[str, Any]], None] | None = None,
    min_interval_s: float = 0.0,
    stop_on_quota: bool = True,
) -> dict[str, Any]:
    results = []
    last_started: float | None = None
    for item in items:
        if min_interval_s > 0 and last_started is not None:
            wait = last_started + float(min_interval_s) - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        last_started = time.monotonic()
        result = run_question(item, query=query, ask=ask, surface=surface)
        results.append(result)
        if on_result:
            on_result(result)
        if stop_on_quota and _is_quota_failure(result):
            summary = summarize(results, surface=surface)
            summary["paused"] = True
            summary["pause_reason"] = "provider_quota"
            return summary
    summary = summarize(results, surface=surface)
    summary["paused"] = False
    summary["pause_reason"] = None
    return summary
