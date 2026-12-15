"""Threshold checks for BI health. External delivery stays off unless authorized."""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

from business_analyzer.ai.bi_telemetry import snapshot as telemetry_snapshot


def _rate(counts: dict[str, Any], failures: str, total: str) -> float | None:
    done = counts.get(total, 0)
    failed = counts.get(failures, 0)
    if not isinstance(done, int) or done <= 0 or not isinstance(failed, (int, float)):
        return None
    return float(failed) / done


def evaluate_alerts(snapshot: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return alert records. Does not send them unless BI_ALERTS_SEND=1."""
    raw = snapshot if snapshot is not None else telemetry_snapshot()
    data: dict[str, Any] = raw if isinstance(raw, dict) else {}
    raw_counts = data.get("counts")
    counts: dict[str, Any] = raw_counts if isinstance(raw_counts, dict) else {}
    alerts: list[dict[str, Any]] = []
    ask_rate = _rate(counts, "ask_failure", "ask_total")
    ask_limit = float(os.getenv("BI_ALERT_ASK_ERROR_RATE", "0.5"))
    if (
        ask_rate is not None
        and ask_rate >= ask_limit
        and counts.get("ask_total", 0) >= 5
    ):
        alerts.append(
            {
                "code": "ask_error_rate",
                "severity": "warning",
                "value": round(ask_rate, 4),
            }
        )
    latency = data.get("latency") if isinstance(data.get("latency"), dict) else {}
    report = latency.get("report_manager_ms") if isinstance(latency, dict) else None
    if isinstance(report, dict) and report.get("p50_ms", 0) >= int(
        os.getenv("BI_ALERT_REPORT_P50_MS", "120000")
    ):
        alerts.append(
            {
                "code": "manager_report_slow",
                "severity": "warning",
                "p50_ms": report.get("p50_ms"),
            }
        )
    if os.getenv("BI_ALERTS_SEND") == "1" and alerts:
        _deliver(alerts)
    return alerts


def _deliver(alerts: list[dict[str, Any]]) -> None:
    webhook = (os.getenv("BI_ALERTS_WEBHOOK") or "").strip()
    if not webhook:
        return
    body = json.dumps({"source": "depotru-bi", "alerts": alerts}).encode("utf-8")
    request = urllib.request.Request(
        webhook,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        response.read(64)
