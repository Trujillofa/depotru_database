"""One monotonic deadline shared by a question's generation and SQL."""

from __future__ import annotations

import contextvars
import time
from collections.abc import Iterator
from contextlib import contextmanager

_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "bi_deadline", default=None
)


@contextmanager
def overall_deadline(seconds: float) -> Iterator[None]:
    token = _deadline.set(time.monotonic() + max(0.0, float(seconds)))
    try:
        yield
    finally:
        _deadline.reset(token)


def remaining_seconds() -> float | None:
    end = _deadline.get()
    if end is None:
        return None
    return end - time.monotonic()
