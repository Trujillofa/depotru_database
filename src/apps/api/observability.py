"""ASGI middleware that attributes BFF request time without touching handlers.

It stamps the monotonic request start on the ASGI scope so a synchronous
endpoint can report how long it waited for a worker thread
(``tools.admission``), and records the end-to-end HTTP duration per fixed
route label. No header, query string, body or credential is read, so the
recorded labels cannot carry PII.
"""

from __future__ import annotations

import time
from typing import Any, Dict

from depotru_tools.latency import get_latency_recorder

# Fixed label map: any other path collapses into ``http.other`` so metric
# cardinality is bounded by this repository, not by caller input.
PATH_LABELS = {
    "/v1/tools/call": "http.tools_call",
    "/v1/assistant/chat": "http.assistant_chat",
    "/v1/health": "http.v1_health",
    "/v1/metrics/latency": "http.metrics_latency",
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

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            recorder.gauge_dec("http.active")
            recorder.observe(label, (time.perf_counter() - started) * 1000.0)
            if status_code:
                recorder.count(f"{label}.{status_code // 100}xx")
