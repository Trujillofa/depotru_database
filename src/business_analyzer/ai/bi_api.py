"""Shared BI report + NL ask runners for BFF ``/v1/bi/*`` (and Flask reuse).

Flask keeps its cache/id protocol; the BFF calls these runners directly and
returns compact JSON for DT Inbox. NL ask is SELECT/WITH-only and uses a
dedicated Vanna accessor (not the Flask request cache).
"""

from __future__ import annotations

import logging
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from business_analyzer.ai.flask_app import (
    brand_report_api_payload,
    cartera_api_payload,
    invoice_summary_api_payload,
    kpi_board_api_payload,
    manager_report_api_payload,
    rotacion_api_payload,
)
from business_analyzer.ai.recommended_reports import recommended_reports_payload

logger = logging.getLogger(__name__)

_ASK_ROW_CAP = 100
_DANGEROUS_SQL = (
    "drop ",
    "delete ",
    "update ",
    "insert ",
    "alter ",
    "create ",
    "truncate ",
    "grant ",
    "revoke ",
    "exec ",
    "execute ",
    "xp_",
    "sp_configure",
)

_vanna_lock = threading.Lock()
_vanna_instance: Any = None
_vanna_factory: Optional[Callable[[], Any]] = None


def set_vanna_factory(factory: Optional[Callable[[], Any]]) -> None:
    """Test/prod hook to inject or clear the NL→SQL engine factory."""
    global _vanna_factory, _vanna_instance
    with _vanna_lock:
        _vanna_factory = factory
        _vanna_instance = None


def reset_vanna_instance() -> None:
    set_vanna_factory(_vanna_factory)


def _new_cache_id(**parts: Any) -> str:
    return uuid.uuid4().hex[:12]


def _strip_flask_download(
    payload: Dict[str, Any], result: Dict[str, Any]
) -> Dict[str, Any]:
    """Map Flask ``/reports/...`` URLs to the BFF file route for inbox clients."""
    out = dict(payload)
    path = result.get("path")
    if path:
        name = Path(str(path)).name
        out["path"] = str(path)
        out["filename"] = name
        out["download_url"] = f"/v1/bi/reports/files/{name}"
    else:
        out["download_url"] = None
    return out


def resolve_report_file(filename: str) -> Path:
    """Safe absolute path under OUTPUT_DIR for a report basename."""
    from business_analyzer.core.config import Config

    output_dir = Config.ensure_output_dir().resolve()
    safe_name = Path(filename).name
    if not safe_name or safe_name in {".", ".."}:
        raise FileNotFoundError("report_filename_invalid")
    target = (output_dir / safe_name).resolve()
    if not str(target).startswith(str(output_dir)):
        raise PermissionError("report_path_forbidden")
    if not target.is_file():
        raise FileNotFoundError("report_not_found")
    return Path(target)


def list_recommended_reports() -> Dict[str, Any]:
    payload: Dict[str, Any] = dict(recommended_reports_payload())
    return payload


def run_manager_report(
    *,
    year: Optional[int] = None,
    month: Optional[int] = None,
    fmt: str = "html",
    branch: Optional[str] = None,
    question: Optional[str] = None,
    provider: Optional[str] = None,
) -> Dict[str, Any]:
    fmt = str(fmt or "html").strip().lower()
    cache_id = _new_cache_id(year=year, month=month, format=fmt)

    if year and month:
        try:
            from business_analyzer.ai.manager_report_routing import ManagerReportMixin
            from business_analyzer.analysis.manager_report.helpers import BRANCH_SLUGS

            branch_code = None
            if branch:
                branch_key = str(branch).strip().lower().replace("-", "_")
                branch_code = {slug: code for code, slug in BRANCH_SLUGS.items()}.get(
                    branch_key
                )
                if branch_code is None and branch_key.upper() in BRANCH_SLUGS:
                    branch_code = branch_key.upper()

            class _Runner(ManagerReportMixin):
                def __init__(self) -> None:
                    self.provider = provider or "grok"
                    self._manager_report_result = None

            result = _Runner()._build_manager_report(
                int(year),
                int(month),
                fmt,
                branch_document_code=branch_code,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("bi manager report failed")
            result = {
                "status": "error",
                "message": f"Error generando el informe gerencial: {exc}",
            }
        return _strip_flask_download(
            manager_report_api_payload(result, cache_id), result
        )

    if question:
        try:
            vn = _get_vanna()
            result = vn.route_manager_report_question(question)
        except Exception as exc:  # noqa: BLE001
            logger.exception("bi manager report NL failed")
            result = {
                "status": "error",
                "message": f"Error generando el informe gerencial: {exc}",
            }
        if result is None:
            return {
                "type": "error",
                "id": cache_id,
                "error": "La pregunta no corresponde a un informe gerencial.",
            }
        return _strip_flask_download(
            manager_report_api_payload(result, cache_id), result
        )

    return {
        "type": "error",
        "id": cache_id,
        "error": "Indica question («informe de mayo 2024») o year y month.",
    }


def run_kpi_board(*, iso_year: int, iso_week: int) -> Dict[str, Any]:
    cache_id = _new_cache_id(iso_year=iso_year, iso_week=iso_week)
    try:
        from business_analyzer.reports.kpi_control_board import build_kpi_board_result

        result = build_kpi_board_result(iso_year=int(iso_year), iso_week=int(iso_week))
    except ValueError as exc:
        result = {"status": "error", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("bi kpi board failed")
        result = {
            "status": "error",
            "message": f"Error generando KPI control board: {exc}",
        }
    return _strip_flask_download(kpi_board_api_payload(result, cache_id), result)


def run_rotacion(
    *,
    as_of_date: str,
    top_n: int = 50,
    demand_mode: str = "warehouse",
    fmt: str = "html",
) -> Dict[str, Any]:
    cache_id = _new_cache_id(as_of_date=as_of_date, top_n=top_n, format=fmt)
    try:
        from business_analyzer.reports.rotacion_existencias import build_rotacion_result

        result = build_rotacion_result(
            as_of_date=str(as_of_date),
            top_n=int(top_n),
            demand_mode=str(demand_mode or "warehouse").strip().lower(),
            fmt=str(fmt or "html").strip().lower(),
        )
    except Exception:  # noqa: BLE001
        logger.exception("bi rotacion failed")
        result = {
            "status": "error",
            "message": (
                "Error generando rotación de existencias. "
                "Revise la fecha/formato o los logs del servidor."
            ),
        }
    return _strip_flask_download(rotacion_api_payload(result, cache_id), result)


def run_cartera(
    *,
    as_of_date: str,
    top_n: int = 25,
    dso_days: int = 30,
    fmt: str = "html",
) -> Dict[str, Any]:
    cache_id = _new_cache_id(as_of_date=as_of_date, top_n=top_n, format=fmt)
    try:
        from business_analyzer.reports.cartera_aging import build_cartera_result

        result = build_cartera_result(
            as_of_date=str(as_of_date),
            top_n=int(top_n),
            dso_days=int(dso_days),
            fmt=str(fmt or "html").strip().lower(),
        )
    except Exception:  # noqa: BLE001
        logger.exception("bi cartera failed")
        result = {
            "status": "error",
            "message": (
                "Error generando cartera / aging. "
                "Revise la fecha/formato o los logs del servidor."
            ),
        }
    return _strip_flask_download(cartera_api_payload(result, cache_id), result)


def run_invoice_summary(
    *,
    invoices: Any,
    document_code: Optional[str] = None,
    fmt: str = "html",
) -> Dict[str, Any]:
    if isinstance(invoices, list):
        invoices_text = " ".join(str(n) for n in invoices)
    else:
        invoices_text = str(invoices or "").strip()
    cache_id = _new_cache_id(invoices=invoices_text, format=fmt)
    if not invoices_text:
        return {
            "type": "error",
            "id": cache_id,
            "error": "Pega al menos un número de factura.",
        }
    try:
        from business_analyzer.reports.invoice_summary import (
            build_invoice_summary_result,
        )

        result = build_invoice_summary_result(
            invoices=invoices_text,
            document_code=(str(document_code).strip().upper() or None)
            if document_code
            else None,
            fmt=str(fmt or "html").strip().lower(),
        )
    except Exception:  # noqa: BLE001
        logger.exception("bi invoice summary failed")
        result = {
            "status": "error",
            "message": (
                "Error generando el resumen de facturas. "
                "Revise los números o los logs del servidor."
            ),
        }
    return _strip_flask_download(invoice_summary_api_payload(result, cache_id), result)


def run_brand_report(
    *,
    brand: str,
    year: Optional[int] = None,
    as_of: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    fmt: str = "html",
) -> Dict[str, Any]:
    cache_id = _new_cache_id(brand=brand, year=year, format=fmt)
    if not brand:
        return {
            "type": "error",
            "id": cache_id,
            "error": "Indica la marca para el informe de marca.",
        }
    try:
        from business_analyzer.reports.brand_report import build_brand_report_result

        result = build_brand_report_result(
            brand=str(brand),
            year=year,
            as_of=str(as_of) if as_of else None,
            start_date=str(start_date) if start_date else None,
            end_date=str(end_date) if end_date else None,
            fmt=str(fmt or "html").strip().lower(),
        )
    except Exception:  # noqa: BLE001
        logger.exception("bi brand report failed")
        result = {
            "status": "error",
            "message": (
                "Error generando informe de marca. "
                "Revise la marca/periodo o los logs del servidor."
            ),
        }
    return _strip_flask_download(brand_report_api_payload(result, cache_id), result)


def is_read_only_sql(sql: str) -> bool:
    """SELECT/WITH only; block stacked statements and DML/DDL/EXEC."""
    if not sql or not str(sql).strip():
        return False
    text = str(sql).strip()
    lowered = text.lower()
    if any(token in lowered for token in _DANGEROUS_SQL):
        return False
    stripped = text.rstrip(";").strip()
    if ";" in stripped:
        return False
    return lowered.startswith("select") or lowered.startswith("with")


def _get_vanna() -> Any:
    global _vanna_instance
    with _vanna_lock:
        if _vanna_instance is not None:
            return _vanna_instance
        if _vanna_factory is not None:
            _vanna_instance = _vanna_factory()
            return _vanna_instance
        # Lazy import of the live EnhancedAIVanna entry (heavy).
        from vanna_grok import EnhancedAIVanna

        vn = EnhancedAIVanna()
        # Connect + train are owned by vanna_grok.main; for BFF we only need
        # generate_sql + run_sql when the process already has DB env.
        try:
            from business_analyzer.core.db_factory import get_database

            db = get_database(reuse=True)
            if hasattr(vn, "_ensure_project_run_sql"):
                vn._ensure_project_run_sql()
            elif not getattr(vn, "run_sql_is_set", False):

                def _run(sql: str, **_kwargs: Any) -> Any:
                    return db.execute_query(sql)

                vn.run_sql = _run
                vn.run_sql_is_set = True
        except Exception:  # noqa: BLE001
            logger.exception("bi ask: could not wire Database into Vanna")
        _vanna_instance = vn
        return _vanna_instance


def _dataframe_to_rows(
    df: Any, *, limit: int
) -> tuple[List[str], List[Dict[str, Any]]]:
    try:
        import pandas as pd

        if df is None:
            return [], []
        if not isinstance(df, pd.DataFrame):
            return [], []
        capped = df.head(int(limit))
        columns = [str(c) for c in capped.columns.tolist()]
        rows: List[Dict[str, Any]] = []
        for record in capped.to_dict(orient="records"):
            rows.append({str(k): _jsonable(v) for k, v in record.items()})
        return columns, rows
    except Exception:  # noqa: BLE001
        return [], []


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:  # noqa: BLE001
            return str(value)
    if isinstance(value, (int, float, str, bool)):
        return value
    try:
        from decimal import Decimal

        if isinstance(value, Decimal):
            return format(value, "f")
    except Exception:  # noqa: BLE001
        pass
    return str(value)


def ask_nl(
    question: str,
    *,
    row_limit: int = _ASK_ROW_CAP,
    allow_llm_to_see_data: bool = False,
    vn: Any = None,
) -> Dict[str, Any]:
    """Generate SQL for a Spanish BI question, enforce read-only, run, return rows."""
    q = (question or "").strip()
    ask_id = _new_cache_id(question=q[:80])
    if not q:
        return {
            "type": "error",
            "id": ask_id,
            "error": "Escribe una pregunta de negocio.",
            "ok": False,
        }

    engine = vn if vn is not None else _get_vanna()
    try:
        sql = engine.generate_sql(
            question=q, allow_llm_to_see_data=bool(allow_llm_to_see_data)
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("bi ask generate_sql failed")
        return {
            "type": "error",
            "id": ask_id,
            "error": f"No se pudo generar SQL: {exc}",
            "ok": False,
        }

    if not isinstance(sql, str) or not sql.strip():
        return {
            "type": "error",
            "id": ask_id,
            "error": "El motor no devolvió SQL.",
            "ok": False,
        }

    looks_like_sql = bool(
        re.search(
            r"\b(select|with|insert|update|delete|drop|alter|create|truncate|exec|execute)\b",
            sql,
            flags=re.IGNORECASE,
        )
    )

    # Manager-report style text answers (prose, not SQL).
    if not looks_like_sql:
        return {
            "type": "text",
            "id": ask_id,
            "ok": True,
            "text": sql,
            "sql": None,
            "columns": [],
            "rows": [],
            "row_count": 0,
        }

    if hasattr(engine, "_ensure_document_exclusion"):
        try:
            sql = engine._ensure_document_exclusion(sql)
        except Exception:  # noqa: BLE001
            logger.exception("bi ask document exclusion failed")

    if not is_read_only_sql(sql):
        return {
            "type": "error",
            "id": ask_id,
            "error": (
                "Solo se permiten consultas de lectura (SELECT/WITH). "
                "La SQL generada fue rechazada."
            ),
            "ok": False,
            "sql": sql,
        }

    try:
        if hasattr(engine, "_ensure_project_run_sql"):
            engine._ensure_project_run_sql()
        df = engine.run_sql(sql=sql)
    except TypeError:
        df = engine.run_sql(sql)
    except Exception as exc:  # noqa: BLE001
        logger.exception("bi ask run_sql failed")
        return {
            "type": "error",
            "id": ask_id,
            "error": f"Error al ejecutar la consulta: {exc}",
            "ok": False,
            "sql": sql,
        }

    columns, rows = _dataframe_to_rows(df, limit=row_limit)
    total = None
    try:
        import pandas as pd

        if isinstance(df, pd.DataFrame):
            total = int(len(df))
    except Exception:  # noqa: BLE001
        total = len(rows)

    return {
        "type": "df",
        "id": ask_id,
        "ok": True,
        "sql": sql,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "total_row_count": total,
        "truncated": bool(total is not None and total > len(rows)),
    }
