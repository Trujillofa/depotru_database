"""Cheap BI health. Never calls a model."""

from __future__ import annotations

import os
from typing import Any, Callable

from business_analyzer.ai.bi_telemetry import snapshot as telemetry_snapshot


def collect_health(
    *,
    probe_db: bool | None = None,
    db_probe: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Return a status document without provider traffic or business rows."""
    if probe_db is None:
        probe_db = os.getenv("BI_HEALTH_PROBE_DB", "1") != "0"
    database: dict[str, Any] = {"probed": False, "ok": None}
    if probe_db:
        database["probed"] = True
        try:
            if db_probe is not None:
                database["ok"] = bool(db_probe())
            else:
                database["ok"] = _probe_select_one()
        except Exception:
            database["ok"] = False
    status = "ok"
    if database["probed"] and database["ok"] is False:
        status = "degraded"
    failover = os.getenv("BI_GROQ_FAILOVER") == "1"
    return {
        "status": status,
        "llm_called": False,
        "database": database,
        "provider": {
            "name": os.getenv("AI_PROVIDER", ""),
            "failover_enabled": failover,
            "local_model_configured": bool(os.getenv("BI_LOCAL_MODEL", "qwen2.5:3b")),
        },
        "telemetry": telemetry_snapshot(),
    }


def _probe_select_one() -> bool:
    from business_analyzer.core.db_factory import get_database

    db = get_database()
    rows = db.execute_query("SELECT 1 AS ok")
    return bool(rows)
