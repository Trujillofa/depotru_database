"""Distinct acceptance adapters. One surface is not evidence for another."""

from __future__ import annotations

import contextvars
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, cast

from business_analyzer.ai.bi_deadline import remaining_seconds
from business_analyzer.core.row_limits import acceptance_row_limit

SURFACES = ("engine", "vanna_http", "bff_http", "inbox_http")
AskFn = Callable[[str], dict[str, Any]]
_MAX_ORPHANS = 2
_SLOTS = threading.BoundedSemaphore(4)
_orphan_lock = threading.Lock()
_orphans = 0


def unexecuted(reason: str) -> dict[str, Any]:
    return {"ok": False, "failure_kind": "unexecuted", "error": reason}


def _timeout() -> dict[str, Any]:
    return {"ok": False, "failure_kind": "timeout", "error": "Tiempo agotado."}


def _budget(timeout_s: float) -> float:
    remaining = remaining_seconds()
    if remaining is None:
        return float(timeout_s)
    return float(min(float(timeout_s), max(0.0, float(remaining))))


def _release_orphan() -> None:
    global _orphans
    with _orphan_lock:
        _orphans = max(0, _orphans - 1)


def _limit(fn: Callable[[], dict[str, Any]], timeout_s: float) -> dict[str, Any]:
    """Return at the deadline and keep timed-out workers inside a fixed cap.

    The leftover reservation is taken before the worker starts, under the same
    lock as the check, so simultaneous callers cannot all pass a stale count.
    Semaphore waiting consumes the same deadline as the work itself.
    """
    global _orphans
    deadline = time.monotonic() + _budget(timeout_s)
    if deadline <= time.monotonic():
        return _timeout()
    with _orphan_lock:
        if _orphans >= _MAX_ORPHANS:
            return _timeout()
        _orphans += 1
    acquired = False
    started = False
    release_slot = False
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not _SLOTS.acquire(timeout=remaining):
            return _timeout()
        acquired = True
        release_slot = True
        if time.monotonic() >= deadline:
            return _timeout()
        box: dict[str, Any] = {}
        done = threading.Event()

        def run() -> None:
            try:
                box["value"] = fn()
            except Exception as exc:  # noqa: BLE001
                box["error"] = exc
            finally:
                _release_orphan()
                done.set()

        context = contextvars.copy_context()
        worker = threading.Thread(
            target=lambda: context.run(run), name="bi-accept", daemon=True
        )
        worker.start()
        started = True
        remaining = deadline - time.monotonic()
        if not done.wait(max(0.0, remaining)) or time.monotonic() >= deadline:
            release_slot = False

            def reap() -> None:
                worker.join()
                _SLOTS.release()

            threading.Thread(target=reap, name="bi-accept-reap", daemon=True).start()
            return _timeout()
        if "error" in box:
            return {
                "ok": False,
                "failure_kind": "ai",
                "error": "No se pudo consultar la superficie.",
            }
        value = box.get("value")
        return value if isinstance(value, dict) else unexecuted("malformed_surface")
    finally:
        if not started:
            _release_orphan()
        if acquired and release_slot:
            _SLOTS.release()


def _json_request(
    url: str,
    *,
    method: str,
    timeout_s: float,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers=headers or {}, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        kind = "auth" if exc.code in {401, 403} else "ai"
        return {"ok": False, "failure_kind": kind}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return unexecuted("surface_unreachable")
    return payload if isinstance(payload, dict) else unexecuted("malformed_surface")


def _acceptance_row_limit() -> int:
    return cast(int, acceptance_row_limit())


def _reject_truncated(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("truncated") is True:
        return {
            "ok": False,
            "failure_kind": "truncated",
            "error": "La respuesta fue truncada; aumente los límites de filas "
            "antes de ejecutar la aceptación.",
            "row_count": payload.get("row_count"),
            "total_row_count": payload.get("total_row_count"),
        }
    return payload


def engine_ask(
    question: str,
    *,
    timeout_s: float = 60,
    allow_truncated: bool = False,
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        from business_analyzer.ai.bi_api import ask_nl

        result = ask_nl(question, row_limit=_acceptance_row_limit())
        if not isinstance(result, dict):
            return unexecuted("engine")
        return result if allow_truncated else _reject_truncated(result)

    return _limit(_call, timeout_s)


def vanna_http_ask(
    question: str,
    *,
    timeout_s: float = 60,
    allow_truncated: bool = False,
) -> dict[str, Any]:
    base = os.getenv("BI_BENCH_VANNA_URL", "").rstrip("/")
    if not base:
        return unexecuted("vanna_http_not_configured")
    deadline = time.monotonic() + timeout_s

    def _remaining() -> float:
        return deadline - time.monotonic()

    def _call() -> dict[str, Any]:
        if _remaining() <= 0:
            return {"ok": False, "failure_kind": "timeout", "error": "Tiempo agotado."}
        query = urllib.parse.urlencode({"question": question})
        generated = _json_request(
            f"{base}/api/v0/generate_sql?{query}",
            method="GET",
            timeout_s=_remaining(),
        )
        if generated.get("failure_kind"):
            return generated
        if generated.get("type") == "error" or generated.get("ok") is False:
            refused = {
                "ok": False,
                "failure_kind": generated.get("failure_kind") or "ai",
            }
            provider_failure = generated.get("provider_failure")
            if isinstance(provider_failure, str):
                refused["provider_failure"] = provider_failure
            return refused
        if generated.get("type") == "text":
            return {"ok": True, "type": "text", "text": generated.get("text")}
        sql = generated.get("text")
        cache_id = generated.get("id")
        if not isinstance(sql, str) or not cache_id:
            return {"ok": False, "failure_kind": "ai"}
        if _remaining() <= 0:
            return {"ok": False, "failure_kind": "timeout", "error": "Tiempo agotado."}
        executed = _json_request(
            f"{base}/api/v0/run_sql?id={urllib.parse.quote(str(cache_id))}",
            method="GET",
            timeout_s=_remaining(),
        )
        if executed.get("type") == "sql_error":
            return {"ok": False, "failure_kind": "invalid_sql", "sql": sql}
        if executed.get("truncated") is True and not allow_truncated:
            return {
                "ok": False,
                "failure_kind": "truncated",
                "error": "La respuesta de Vanna fue truncada por MAX_DISPLAY_ROWS.",
                "sql": sql,
                "truncated": True,
                "row_count": executed.get("returned_row_count"),
                "total_row_count": executed.get("total_row_count"),
            }
        frame = executed.get("df_raw") or executed.get("df")
        rows = []
        if isinstance(frame, str):
            parsed = json.loads(frame)
            if isinstance(parsed, list):
                rows = parsed
        result: dict[str, Any] = {
            "ok": True,
            "type": "df",
            "sql": sql,
            "rows": rows,
        }
        if allow_truncated:
            returned = executed.get("returned_row_count")
            if not isinstance(returned, int):
                returned = len(rows)
            result.update(
                {
                    "row_limit": executed.get("row_limit"),
                    "row_count": returned,
                    "returned_row_count": returned,
                    "total_row_count": executed.get("total_row_count"),
                    "truncated": bool(executed.get("truncated")),
                    "warning": executed.get("warning"),
                }
            )
        return result

    return _limit(_call, timeout_s)


def bff_http_ask(
    question: str,
    *,
    timeout_s: float = 60,
    allow_truncated: bool = False,
) -> dict[str, Any]:
    base = os.getenv("BI_BENCH_BFF_URL", "").rstrip("/")
    key = os.getenv("BI_BENCH_API_KEY", "")
    if not base or not key:
        return unexecuted("bff_http_not_configured")
    deadline = time.monotonic() + _budget(timeout_s)

    def _call() -> dict[str, Any]:
        left = deadline - time.monotonic()
        if left <= 0:
            return _timeout()
        payload = _json_request(
            f"{base}/v1/bi/ask",
            method="POST",
            timeout_s=left,
            headers={
                "Content-Type": "application/json",
                "X-API-Key": key,
                "X-Audience": os.getenv("BI_BENCH_AUDIENCE", "bi"),
            },
            body={"question": question, "row_limit": _acceptance_row_limit()},
        )
        result = payload.get("result") if isinstance(payload, dict) else None
        if isinstance(result, dict):
            return result if allow_truncated else _reject_truncated(result)
        return payload

    return _limit(_call, timeout_s)


def inbox_http_ask(
    question: str,
    *,
    timeout_s: float = 60,
    allow_truncated: bool = False,
) -> dict[str, Any]:
    base = os.getenv("BI_BENCH_INBOX_URL", "").rstrip("/")
    cookie = os.getenv("BI_BENCH_INBOX_COOKIE", "")
    if not base or not cookie:
        return unexecuted("inbox_http_not_configured")
    deadline = time.monotonic() + _budget(timeout_s)

    def _call() -> dict[str, Any]:
        left = deadline - time.monotonic()
        if left <= 0:
            return _timeout()
        payload = _json_request(
            f"{base}/api/bi/ask",
            method="POST",
            timeout_s=left,
            headers={"Content-Type": "application/json", "Cookie": cookie},
            body={"question": question, "row_limit": _acceptance_row_limit()},
        )
        result = payload.get("result") if isinstance(payload, dict) else None
        if isinstance(result, dict):
            return result if allow_truncated else _reject_truncated(result)
        return payload

    return _limit(_call, timeout_s)


def ask_for(surface: str) -> AskFn:
    if surface == "engine":
        return engine_ask
    if surface == "vanna_http":
        return vanna_http_ask
    if surface == "bff_http":
        return bff_http_ask
    if surface == "inbox_http":
        return inbox_http_ask
    raise ValueError(f"unknown surface {surface}")


def readonly_query(sql: str, *, timeout_s: int = 30) -> list[dict[str, Any]]:
    from business_analyzer.core.db_factory import get_database

    remaining = remaining_seconds()
    if remaining is not None and remaining <= 0:
        raise TimeoutError("deadline")
    if remaining is not None:
        timeout_s = max(1, min(int(timeout_s), int(remaining) or 1))
    db = get_database()
    rows = db.execute_readonly_query(sql, timeout=timeout_s)
    return [dict(row) for row in rows]
