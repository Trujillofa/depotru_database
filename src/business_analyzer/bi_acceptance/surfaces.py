"""Distinct acceptance adapters. One surface is not evidence for another."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import Any, Callable

SURFACES = ("engine", "vanna_http", "bff_http", "inbox_http")
AskFn = Callable[[str], dict[str, Any]]


def unexecuted(reason: str) -> dict[str, Any]:
    return {"ok": False, "failure_kind": "unexecuted", "error": reason}


def _limit(fn: Callable[[], dict[str, Any]], timeout_s: float) -> dict[str, Any]:
    """Return when the deadline expires. Do not wait for the worker to finish."""
    if timeout_s <= 0:
        return {"ok": False, "failure_kind": "timeout", "error": "Tiempo agotado."}
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bi-accept")
    future = pool.submit(fn)
    try:
        return future.result(timeout=timeout_s)
    except FuturesTimeout:
        future.cancel()
        return {"ok": False, "failure_kind": "timeout", "error": "Tiempo agotado."}
    except Exception:
        return {
            "ok": False,
            "failure_kind": "ai",
            "error": "No se pudo consultar la superficie.",
        }
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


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


def engine_ask(question: str, *, timeout_s: float = 60) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        from business_analyzer.ai.bi_api import ask_nl

        result = ask_nl(question)
        return result if isinstance(result, dict) else unexecuted("engine")

    return _limit(_call, timeout_s)


def vanna_http_ask(question: str, *, timeout_s: float = 60) -> dict[str, Any]:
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
        frame = executed.get("df")
        rows: list[Any] = []
        if isinstance(frame, str):
            parsed = json.loads(frame)
            if isinstance(parsed, list):
                rows = parsed
        return {"ok": True, "type": "df", "sql": sql, "rows": rows}

    return _limit(_call, timeout_s)


def bff_http_ask(question: str, *, timeout_s: float = 60) -> dict[str, Any]:
    base = os.getenv("BI_BENCH_BFF_URL", "").rstrip("/")
    key = os.getenv("BI_BENCH_API_KEY", "")
    if not base or not key:
        return unexecuted("bff_http_not_configured")

    def _call() -> dict[str, Any]:
        payload = _json_request(
            f"{base}/v1/bi/ask",
            method="POST",
            timeout_s=timeout_s,
            headers={
                "Content-Type": "application/json",
                "X-API-Key": key,
                "X-Audience": os.getenv("BI_BENCH_AUDIENCE", "bi"),
            },
            body={"question": question},
        )
        result = payload.get("result") if isinstance(payload, dict) else None
        return result if isinstance(result, dict) else payload

    return _limit(_call, timeout_s)


def inbox_http_ask(question: str, *, timeout_s: float = 60) -> dict[str, Any]:
    base = os.getenv("BI_BENCH_INBOX_URL", "").rstrip("/")
    cookie = os.getenv("BI_BENCH_INBOX_COOKIE", "")
    if not base or not cookie:
        return unexecuted("inbox_http_not_configured")

    def _call() -> dict[str, Any]:
        payload = _json_request(
            f"{base}/api/bi/ask",
            method="POST",
            timeout_s=timeout_s,
            headers={"Content-Type": "application/json", "Cookie": cookie},
            body={"question": question},
        )
        result = payload.get("result") if isinstance(payload, dict) else None
        return result if isinstance(result, dict) else payload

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

    db = get_database()
    rows = db.execute_readonly_query(sql, timeout=timeout_s)
    return [dict(row) for row in rows]
