"""In-process BI counters. No question text, SQL text, or row values."""

from __future__ import annotations

import threading
import time
from typing import Any

_lock = threading.Lock()
_started = time.time()
_counts: dict[str, int] = {}
_latency_ms: dict[str, list[int]] = {}
_MAX_SAMPLES = 200


def reset() -> None:
    with _lock:
        _counts.clear()
        _latency_ms.clear()


def increment(name: str, amount: int = 1) -> None:
    token = "".join(ch for ch in name if ch.isalnum() or ch == "_")[:80]
    if not token:
        return
    with _lock:
        _counts[token] = _counts.get(token, 0) + amount


def observe_ms(name: str, elapsed_ms: int) -> None:
    if elapsed_ms < 0:
        return
    token = "".join(ch for ch in name if ch.isalnum() or ch == "_")[:80]
    if not token:
        return
    with _lock:
        bucket = _latency_ms.setdefault(token, [])
        bucket.append(int(elapsed_ms))
        if len(bucket) > _MAX_SAMPLES:
            del bucket[: len(bucket) - _MAX_SAMPLES]


def record_provider_event(event: str, *, provider: str, status: str) -> None:
    increment(f"provider_{event}")
    safe_status = "".join(ch for ch in status if ch.isalnum())[:12] or "unknown"
    safe_provider = "".join(ch for ch in provider if ch.isalnum())[:20] or "unknown"
    increment(f"provider_{safe_provider}_{safe_status}")


def snapshot() -> dict[str, Any]:
    with _lock:
        counts = dict(_counts)
        latency: dict[str, Any] = {}
        for name, samples in _latency_ms.items():
            ordered = sorted(samples)
            if not ordered:
                continue
            latency[name] = {
                "n": len(ordered),
                "p50_ms": ordered[len(ordered) // 2],
                "max_ms": ordered[-1],
            }
    return {
        "uptime_s": int(time.time() - _started),
        "counts": counts,
        "latency": latency,
    }
