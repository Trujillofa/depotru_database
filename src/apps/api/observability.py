"""ASGI middleware that attributes BFF request time without touching handlers.

It stamps the monotonic request start on the ASGI scope so a synchronous
endpoint can report how long it waited for a worker thread
(``tools.admission``), and records the end-to-end HTTP duration per fixed
route label. No header, query string, body or credential is read, so the
recorded labels cannot carry PII.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict

from depotru_tools.latency import get_latency_recorder

logger = logging.getLogger("apps.api.bff")

# Fixed label map: any other path collapses into ``http.other`` so metric
# cardinality is bounded by this repository, not by caller input.
PATH_LABELS = {
    "/v1/tools/call": "http.tools_call",
    "/v1/assistant/chat": "http.assistant_chat",
    "/v1/health": "http.v1_health",
    "/v1/metrics/latency": "http.metrics_latency",
    "/v1/bi/reports/manager": "http.bi_manager",
    "/healthz": "http.healthz",
}

REQUEST_STARTED_ATTR = "depotru_request_started"


class LatencyMiddleware:
    """Pure-ASGI middleware: stamps the start, records end-to-end duration."""

    def __init__(self, app: Any, **_: Any) -> None:
        self.app = app

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        state = scope.setdefault("state", {})
        state[REQUEST_STARTED_ATTR] = started

        path = scope.get("path") or ""
        label = PATH_LABELS.get(path, "http.other")
        recorder = get_latency_recorder()
        recorder.gauge_inc("http.active")
        status_code = 0

        async def send_wrapper(message: Dict[str, Any]) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status") or 0)
            await send(message)

        error_name = ""
        try:
            await self.app(scope, receive, send_wrapper)
        except BaseException as exc:
            error_name = type(exc).__name__
            raise
        finally:
            duration_ms = (time.perf_counter() - started) * 1000.0
            recorder.gauge_dec("http.active")
            recorder.observe(label, duration_ms)
            if status_code:
                recorder.count(f"{label}.{status_code // 100}xx")
            # Fixed labels only: no path, query, actor, body or credential data.
            # Slow/failed manager requests become diagnosable without PII.
            if (
                label == "http.bi_manager"
                or status_code >= 500
                or duration_ms >= 10_000
                or error_name
            ):
                logger.warning(
                    "bff_request label=%s status=%s duration_ms=%.0f error=%s",
                    label,
                    status_code,
                    round(duration_ms),
                    error_name or "none",
                )
