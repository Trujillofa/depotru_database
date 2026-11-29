"""Bounded, aggregate latency attribution for BFF tool calls (BFF-LATENCIA).

``catalog.quote_search`` runs three sequential stages behind one HTTP call:
an optional Magento display lookup, the J3 price/IVA/stock authority (with a
phrase→token SQL fallback) and product building. The caller only ever sees the
end-to-end number, so that number cannot say which stage consumed the inbox
client's 8 s budget. This module records cheap, in-process, non-PII stage
samples, counters and gauges that ``GET /v1/metrics/latency`` and the offline
harness read.

Contract:
- Labels are fixed stage names written by this repository. Never pass query
  text, SKU, customer, session, header or credential values as a label.
- Storage is bounded (``BFF_LATENCY_SAMPLES`` per stage, default 512) and
  thread-safe; recording must never raise into a request path.
- Quantiles are nearest-rank over the retained window, not a fitted model.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Deque, Dict, List, Optional

_SAMPLE_CAP_DEFAULT = 512
_MAX_STAGES_DEFAULT = 96
_LABEL_LIMIT = 64

# Tools whose caller (the depotru-inbox BFF client) allows 8 s per call
# (``lib/bff.ts``: CATALOG_TIMEOUT_MS). The request budget is that wall clock
# minus a safety margin so the BFF answers before the client aborts.
CATALOG_TOOLS = ("catalog.quote_search", "catalog.quote_skus")
_DEFAULT_TOOL_BUDGET_SEC = 8.0
_DEADLINE_MARGIN_SEC = 0.25


class DeadlineExceeded(RuntimeError):
    """The request budget ran out before a downstream stage could start.

    Raised instead of starting work that cannot finish inside the caller's
    deadline: a graceful ``status=error`` beats a client-side transport abort,
    and it never fabricates an ``empty`` answer.
    """


@dataclass(frozen=True)
class Deadline:
    """Absolute per-call deadline on the monotonic clock."""

    expires_at: float
    budget_sec: float

    def remaining(self) -> float:
        return self.expires_at - time.perf_counter()

    def expired(self) -> bool:
        return self.remaining() <= 0.0


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def tool_budget_seconds(tool_name: str) -> Optional[float]:
    """Server-side budget for ``tool_name``, or ``None`` when it has no deadline.

    Only tools whose caller publishes a fixed client timeout get one; unknown
    tools keep their previous unbounded behaviour.
    """
    if tool_name not in CATALOG_TOOLS:
        return None
    total = _env_float("BFF_TOOL_DEADLINE_SEC", _DEFAULT_TOOL_BUDGET_SEC)
    margin = _env_float("BFF_DEADLINE_MARGIN_SEC", _DEADLINE_MARGIN_SEC)
    return max(0.5, total - max(0.0, margin))


def make_deadline(
    tool_name: str, *, started_at: Optional[float] = None
) -> Optional[Deadline]:
    """Deadline for one call, anchored at request receipt when known."""
    budget = tool_budget_seconds(tool_name)
    if budget is None:
        return None
    start = time.perf_counter() if started_at is None else started_at
    return Deadline(expires_at=start + budget, budget_sec=budget)


def _quantile(ordered: List[float], q: float) -> float:
    """Nearest-rank quantile over an already sorted, non-empty list."""
    rank = math.ceil(len(ordered) * q)
    return ordered[max(0, min(rank, len(ordered)) - 1)]


def _round(value: float) -> float:
    return round(value, 3)


class StageRecorder:
    """Thread-safe bounded recorder of stage durations, counters and gauges."""

    def __init__(
        self,
        sample_cap: int = _SAMPLE_CAP_DEFAULT,
        max_stages: int = _MAX_STAGES_DEFAULT,
    ) -> None:
        self.sample_cap = max(1, int(sample_cap))
        self.max_stages = max(1, int(max_stages))
        self.since_epoch = time.time()
        self._lock = threading.Lock()
        self._samples: Dict[str, Deque[float]] = {}
        self._stage_counts: Dict[str, int] = {}
        self._counters: Dict[str, int] = {}
        # gauge name -> [current, peak]
        self._gauges: Dict[str, List[int]] = {}

    def _label(self, name: object) -> str:
        label = str(name or "").strip()[:_LABEL_LIMIT]
        if not label or "/" in label or "?" in label:
            return "invalid"
        if label not in self._samples and len(self._samples) >= self.max_stages:
            return "overflow"
        return label

    def observe(self, stage: str, milliseconds: float) -> None:
        try:
            value = float(milliseconds)
        except (TypeError, ValueError):
            return
        if math.isnan(value) or math.isinf(value):
            return
        value = max(0.0, value)
        with self._lock:
            label = self._label(stage)
            samples = self._samples.get(label)
            if samples is None:
                samples = deque(maxlen=self.sample_cap)
                self._samples[label] = samples
            samples.append(value)
            self._stage_counts[label] = self._stage_counts.get(label, 0) + 1

    def count(self, name: str, amount: int = 1) -> None:
        label = str(name or "").strip()[:_LABEL_LIMIT]
        if not label:
            return
        with self._lock:
            if label not in self._counters and len(self._counters) >= self.max_stages:
                label = "overflow"
            self._counters[label] = self._counters.get(label, 0) + int(amount)

    def gauge_inc(self, name: str) -> None:
        label = str(name or "").strip()[:_LABEL_LIMIT]
        if not label:
            return
        with self._lock:
            entry = self._gauges.setdefault(label, [0, 0])
            entry[0] += 1
            entry[1] = max(entry[1], entry[0])

    def gauge_dec(self, name: str) -> None:
        label = str(name or "").strip()[:_LABEL_LIMIT]
        if not label:
            return
        with self._lock:
            entry = self._gauges.setdefault(label, [0, 0])
            entry[0] = max(0, entry[0] - 1)

    def snapshot(self) -> Dict[str, object]:
        with self._lock:
            stages: Dict[str, Dict[str, float]] = {}
            for label, samples in sorted(self._samples.items()):
                ordered = sorted(samples)
                total = self._stage_counts.get(label, len(ordered))
                stages[label] = {
                    "count": total,
                    "sampled": len(ordered),
                    "p50_ms": _round(_quantile(ordered, 0.50)),
                    "p95_ms": _round(_quantile(ordered, 0.95)),
                    "max_ms": _round(ordered[-1]),
                    "mean_ms": _round(sum(ordered) / len(ordered)),
                }
            return {
                "stages": stages,
                "counters": dict(sorted(self._counters.items())),
                "gauges": {
                    name: {"current": entry[0], "peak": entry[1]}
                    for name, entry in sorted(self._gauges.items())
                },
                "window": {
                    "sample_cap": self.sample_cap,
                    "max_stages": self.max_stages,
                    "since_epoch": _round(self.since_epoch),
                    "quantile": "nearest_rank",
                },
            }

    def reset(self) -> None:
        with self._lock:
            self._samples.clear()
            self._stage_counts.clear()
            self._counters.clear()
            self._gauges.clear()
            self.since_epoch = time.time()


_recorder: Optional[StageRecorder] = None
_recorder_lock = threading.Lock()


def get_latency_recorder() -> StageRecorder:
    """Process-wide recorder; the sample cap is read on first use."""
    global _recorder
    with _recorder_lock:
        if _recorder is None:
            raw = os.getenv("BFF_LATENCY_SAMPLES")
            try:
                cap = int(raw) if raw and raw.strip() else _SAMPLE_CAP_DEFAULT
            except ValueError:
                cap = _SAMPLE_CAP_DEFAULT
            _recorder = StageRecorder(sample_cap=cap)
        return _recorder


def reset_latency_recorder() -> None:
    """Test helper: drop the singleton so env knobs and windows are fresh."""
    global _recorder
    with _recorder_lock:
        _recorder = None


def snapshot_latency() -> Dict[str, object]:
    """Aggregate snapshot plus the effective deadline configuration."""
    return {
        "latency": get_latency_recorder().snapshot(),
        "deadlines": {
            "tools": list(CATALOG_TOOLS),
            "tool_budget_sec": _env_float(
                "BFF_TOOL_DEADLINE_SEC", _DEFAULT_TOOL_BUDGET_SEC
            ),
            "margin_sec": _env_float("BFF_DEADLINE_MARGIN_SEC", _DEADLINE_MARGIN_SEC),
        },
    }
