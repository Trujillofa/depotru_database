"""Validated row-limit configuration shared by BI surfaces and acceptance.

Production defaults stay small for interactive UI responses. Isolated staging
may raise all three limits together; acceptance validates them before any live
question is sent and rejects truncated responses instead of comparing prefixes.
"""

from __future__ import annotations

import os
from typing import Iterable

MAX_CONFIGURED_ROWS = 50_000
DEFAULT_BFF_MAX_ROWS = 500
DEFAULT_ACCEPTANCE_ROWS = 5_000
DEFAULT_VANNA_DISPLAY_ROWS = 100


class RowLimitConfigurationError(ValueError):
    """Raised when a row-limit env var is malformed or out of range."""


def parse_row_limit(
    name: str,
    default: int,
    *,
    maximum: int = MAX_CONFIGURED_ROWS,
) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        value = default
    else:
        try:
            value = int(raw, 10)
        except ValueError as exc:
            raise RowLimitConfigurationError(
                f"{name} debe ser un número entero positivo."
            ) from exc
    if value < 1:
        raise RowLimitConfigurationError(f"{name} debe ser mayor o igual a 1.")
    if value > maximum:
        raise RowLimitConfigurationError(f"{name} no puede superar {maximum} filas.")
    return value


def bff_max_row_limit() -> int:
    return parse_row_limit("BI_ASK_MAX_ROW_LIMIT", DEFAULT_BFF_MAX_ROWS)


def acceptance_row_limit() -> int:
    return parse_row_limit("BI_ACCEPTANCE_ROW_LIMIT", DEFAULT_ACCEPTANCE_ROWS)


def truncation_warning(*, limit: int | None = None, total: int | None = None) -> str:
    """User-facing notice that a displayed result set is incomplete."""
    if isinstance(limit, int) and isinstance(total, int) and total > limit:
        return (
            f"La respuesta está truncada: se muestran {limit} de {total} filas "
            "y no representa el conjunto completo."
        )
    if isinstance(limit, int):
        return (
            f"La respuesta está truncada a las primeras {limit} filas "
            "y no representa el conjunto completo de filas."
        )
    return "La respuesta está truncada y no representa el conjunto completo de filas."


def vanna_display_row_limit() -> int:
    return parse_row_limit("MAX_DISPLAY_ROWS", DEFAULT_VANNA_DISPLAY_ROWS)


def validate_live_limits(surfaces: Iterable[str]) -> dict[str, int]:
    """Validate configured limits for the selected live surfaces."""
    selected = set(surfaces)
    requested = acceptance_row_limit()
    limits = {"acceptance_row_limit": requested}
    if "bff_http" in selected or "inbox_http" in selected:
        maximum = bff_max_row_limit()
        limits["bff_max_row_limit"] = maximum
        if maximum < requested:
            raise RowLimitConfigurationError(
                "BI_ASK_MAX_ROW_LIMIT es menor que BI_ACCEPTANCE_ROW_LIMIT; "
                "el BFF rechazaría las solicitudes de aceptación."
            )
    if "vanna_http" in selected:
        maximum = vanna_display_row_limit()
        limits["vanna_display_max_rows"] = maximum
        if maximum < requested:
            raise RowLimitConfigurationError(
                "MAX_DISPLAY_ROWS es menor que BI_ACCEPTANCE_ROW_LIMIT; "
                "Vanna truncaría las respuestas de aceptación."
            )
    return limits
