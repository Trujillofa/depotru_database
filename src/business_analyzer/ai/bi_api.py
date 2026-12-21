"""Shared BI report + NL ask runners for BFF ``/v1/bi/*`` (and Flask reuse).

Flask keeps its cache/id protocol; the BFF calls these runners directly and
returns compact JSON for DT Inbox. NL ask is SELECT/WITH-only and uses a
dedicated Vanna accessor (not the Flask request cache).
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, cast

from business_analyzer.ai.flask_app import (
    brand_report_api_payload,
    cartera_api_payload,
    invoice_summary_api_payload,
    kpi_board_api_payload,
    manager_report_api_payload,
    rotacion_api_payload,
)
from business_analyzer.ai.recommended_reports import (
    MONTH_NAMES_ES,
    recommended_reports_payload,
)
from depotru_kernel.documents import (
    CANONICAL_EXCLUDED_DOCUMENT_CODES,
    excluded_document_sql_in_list,
)

logger = logging.getLogger(__name__)

_ASK_ROW_CAP = 100
_DEFAULT_ASK_QUERY_TIMEOUT_SEC = 60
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

_BANCO_DATOS_RE = re.compile(r"\bbanco_datos\b", flags=re.IGNORECASE)
_TSQL_DIALECT = "tsql"


class DocumentExclusionError(ValueError):
    """Raised when a document/sales query cannot verify canonical exclusions."""


_vanna_lock = threading.Lock()
_vanna_instance: Any = None
_vanna_factory: Optional[Callable[[], Any]] = None
_report_cache: Dict[tuple, tuple[float, Dict[str, Any], str]] = {}
_report_cache_lock = threading.Lock()
_PRIVATE_PAYLOAD_KEYS = (
    "artifact_id",
    "download_url",
    "path",
    "token",
    "storage_dir",
)


def _report_cache_ttl() -> int:
    raw = os.getenv("BI_REPORT_CACHE_SECONDS", "90")
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def clear_report_cache() -> None:
    """Drop reusable report content. Does not delete artifacts."""
    with _report_cache_lock:
        _report_cache.clear()


def _report_cache_get(key: tuple) -> Optional[tuple[Dict[str, Any], str]]:
    ttl = _report_cache_ttl()
    if ttl <= 0:
        return None
    now = time.monotonic()
    with _report_cache_lock:
        item = _report_cache.get(key)
        if item is None:
            return None
        stored, payload, content_path = item
        if now - stored > ttl or not Path(content_path).is_file():
            _report_cache.pop(key, None)
            return None
        return dict(payload), content_path


def _report_cache_put(key: tuple, payload: Dict[str, Any], content_path: str) -> None:
    if _report_cache_ttl() <= 0:
        return
    if payload.get("status") == "error" or payload.get("type") == "error":
        return
    safe = {
        key_name: value
        for key_name, value in payload.items()
        if key_name not in _PRIVATE_PAYLOAD_KEYS
    }
    with _report_cache_lock:
        _report_cache[key] = (time.monotonic(), safe, content_path)
        if len(_report_cache) > 32:
            oldest = min(_report_cache, key=lambda item: _report_cache[item][0])
            _report_cache.pop(oldest, None)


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
    if path and Path(str(path)).is_file():
        from business_analyzer.ai.bi_artifacts import publish_immutable_report

        published = publish_immutable_report(
            Path(str(path)),
            report_type=str(payload.get("type") or "report"),
            owner=None,
            request_id=str(payload.get("id") or ""),
        )
        out["artifact_id"] = published["artifact_id"]
        out["filename"] = published["friendly_name"]
        out["download_url"] = f"/v1/bi/reports/files/{published['artifact_id']}"
        out["path"] = str(Path(published["storage_dir"]) / published["friendly_name"])
    elif path:
        name = Path(str(path)).name
        out["path"] = str(path)
        out["filename"] = name
        out["download_url"] = None
    else:
        out["download_url"] = None
    return out


def _manager_content_payload(result: Dict[str, Any], cache_id: str) -> Dict[str, Any]:
    """Reusable report fields. Authorization ids are attached per requester."""
    if result.get("status") != "success":
        return {
            "type": "error",
            "id": cache_id,
            "error": result.get("message") or "Error generando el informe gerencial.",
            "ok": False,
        }
    from business_analyzer.ai.flask_app import manager_report_status_text

    return {
        "type": "manager_report",
        "id": cache_id,
        "ok": True,
        "text": result.get("message") or "",
        "status_text": manager_report_status_text(result),
        "format": result.get("format"),
        "year": result.get("year"),
        "month": result.get("month"),
        "summary": result.get("summary") or {},
        "record_count": result.get("record_count", 0),
        "status": "success",
    }


def _with_fresh_artifact(
    payload: Dict[str, Any], content_path: str, cache_id: str
) -> Dict[str, Any]:
    """Publish a new authorized copy. Never reuse another requester's id."""
    out = {
        key: value
        for key, value in payload.items()
        if key not in _PRIVATE_PAYLOAD_KEYS and key != "cache"
    }
    out["id"] = cache_id
    source = Path(content_path)
    if not source.is_file():
        return out
    from business_analyzer.ai.bi_artifacts import publish_immutable_report

    published = publish_immutable_report(
        source,
        report_type=str(payload.get("type") or "manager_report"),
        owner=None,
        request_id=cache_id,
    )
    out["artifact_id"] = published["artifact_id"]
    out["filename"] = published["friendly_name"]
    out["download_url"] = f"/v1/bi/reports/files/{published['artifact_id']}"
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


def _manager_observation(
    payload: Dict[str, Any],
    *,
    request_id: str,
    started: float,
    cache_hit: bool,
    failure_kind: Optional[str] = None,
) -> Dict[str, Any]:
    payload["request_id"] = request_id
    payload["duration_ms"] = int((time.perf_counter() - started) * 1000)
    payload["cache"] = {
        "hit": bool(cache_hit),
        "ttl_seconds": _report_cache_ttl(),
    }
    if failure_kind:
        payload["failure_kind"] = failure_kind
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
    started = time.perf_counter()

    if year and month:
        try:
            from business_analyzer.ai.manager_report_routing import ManagerReportMixin
            from business_analyzer.analysis.manager_report.helpers import BRANCH_SLUGS

            if not 1 <= int(month) <= 12 or not 2000 <= int(year) <= 2100:
                payload = _manager_content_payload(
                    {
                        "status": "error",
                        "message": (
                            "Periodo inválido. Indique un mes entre 1 y 12 y un año válido."
                        ),
                    },
                    cache_id,
                )
                return _manager_observation(
                    payload,
                    request_id=cache_id,
                    started=started,
                    cache_hit=False,
                    failure_kind="invalid_request",
                )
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
                    self.provider = (
                        provider  # ReportAIInsights resolves configured defaults.
                    )

            cache_key = (int(year), int(month), fmt, branch_code, provider)
            cached = _report_cache_get(cache_key)
            if cached is not None:
                from business_analyzer.ai.bi_telemetry import increment

                increment("report_manager_cache_hit")
                base, content_path = cached
                payload = _with_fresh_artifact(base, content_path, cache_id)
                return _manager_observation(
                    payload,
                    request_id=cache_id,
                    started=started,
                    cache_hit=True,
                )

            result = _Runner()._build_manager_report(
                int(year),
                int(month),
                fmt,
                branch_document_code=branch_code,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("bi manager report failed")
            kind = (
                "timeout"
                if isinstance(exc, TimeoutError)
                or "timeout" in type(exc).__name__.lower()
                else "generation"
            )
            result = {
                "status": "error",
                "message": "Error generando el informe gerencial.",
                "failure_kind": kind,
            }
            cache_key = None
        payload = _manager_content_payload(result, cache_id)
        failure_kind = (
            result.get("failure_kind")
            if isinstance(result, dict) and result.get("status") != "success"
            else None
        )
        if isinstance(failure_kind, str):
            payload["failure_kind"] = failure_kind
        phase = result.get("phase_ms") if isinstance(result, dict) else None
        if isinstance(phase, dict):
            payload["phase_ms"] = phase
            from business_analyzer.ai.bi_telemetry import increment, observe_ms

            increment("report_manager")
            observe_ms("report_manager_ms", int(phase.get("report_generate") or 0))
        content_path = str(result.get("path") or "") if isinstance(result, dict) else ""
        if (
            cache_key is not None
            and result.get("status") == "success"
            and content_path
            and Path(content_path).is_file()
        ):
            _report_cache_put(cache_key, payload, content_path)
        if result.get("status") == "success" and content_path:
            payload = _with_fresh_artifact(payload, content_path, cache_id)
        return _manager_observation(
            payload,
            request_id=cache_id,
            started=started,
            cache_hit=False,
            failure_kind=failure_kind if isinstance(failure_kind, str) else None,
        )

    if question:
        try:
            vn = _get_vanna()
            result = vn.route_manager_report_question(question)
        except Exception:  # noqa: BLE001
            logger.exception("bi manager report NL failed")
            result = {
                "status": "error",
                "message": "Error generando el informe gerencial.",
            }
        if result is None:
            return {
                "type": "error",
                "id": cache_id,
                "error": "La pregunta no corresponde a un informe gerencial.",
            }
        payload = _strip_flask_download(
            manager_report_api_payload(result, cache_id), result
        )
        payload.pop("path", None)
        return payload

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
    except Exception:  # noqa: BLE001
        logger.exception("bi kpi board failed")
        result = {
            "status": "error",
            "message": "Error generando KPI control board.",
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


def _transport_input_dir() -> Path:
    """Carpeta de entrada configurable para el reporte de costo de transporte."""
    raw = (os.getenv("TRANSPORT_COST_INPUT_DIR") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path(__file__).resolve().parents[3] / "reports"


def run_transport_cost_report(
    *,
    year: Optional[int] = None,
    month: Optional[int] = None,
    fmt: str = "html",
) -> Dict[str, Any]:
    """Generar HTML/MD/XLSX del costo real de transporte para Consultas BI.

    Descubre ``freight_cargue_<mes>_<año>.xlsx`` (o
    ``TRANSPORT_COST_FREIGHT_XLSX``) y ``trip_log_<mes>_<año>.(xlsx|csv|tsv)``
    en ``TRANSPORT_COST_INPUT_DIR`` / ``reports`` del repo. Los artefactos se
    escriben en ``OUTPUT_DIR`` para que los sirva ``/v1/bi/reports/files``.
    """
    cache_id = _new_cache_id(year=year, month=month, format=fmt)
    fmt_norm = str(fmt or "html").strip().lower()
    if fmt_norm == "markdown":
        fmt_norm = "md"
    if fmt_norm not in {"html", "md", "xlsx"}:
        return {
            "type": "error",
            "id": cache_id,
            "error": "Formato no soportado; use html, xlsx o md.",
        }

    try:
        from business_analyzer.core.config import Config
        from business_analyzer.reports.transport_cost_monthly import (
            default_freight_workbook,
            discover_trip_log,
            month_slug,
            resolve_target_period,
        )
        from business_analyzer.reports.transport_cost_report import (
            TransportCostConfig,
            export_xlsx,
            render_html,
            render_markdown,
        )
        from business_analyzer.reports.transport_cost_report import (
            run_transport_cost_report as build_report,
        )
        from depotru_kernel.money import format_cop, format_pct

        target_year, target_month = resolve_target_period(year, month)
        input_dir = _transport_input_dir()
        freight_raw = (os.getenv("TRANSPORT_COST_FREIGHT_XLSX") or "").strip()
        if freight_raw:
            freight_xlsx = Path(freight_raw).expanduser()
        else:
            freight_xlsx = default_freight_workbook(
                input_dir, target_year, target_month
            )
            if not freight_xlsx.is_file():
                alternate = Config.ensure_output_dir() / freight_xlsx.name
                if alternate.is_file():
                    freight_xlsx = alternate
        if not freight_xlsx.is_file():
            return {
                "type": "error",
                "id": cache_id,
                "error": (
                    f"No existe el reporte de flete {freight_xlsx.name}. "
                    "Genere primero depotru-freight-analysis para ese periodo "
                    "o configure TRANSPORT_COST_FREIGHT_XLSX."
                ),
            }

        trip_raw = (os.getenv("TRANSPORT_COST_TRIP_LOG") or "").strip()
        if trip_raw:
            trip_log = Path(trip_raw).expanduser()
            if not trip_log.is_file():
                return {
                    "type": "error",
                    "id": cache_id,
                    "error": f"No existe el log de viajes {trip_log}.",
                }
        else:
            trip_log = discover_trip_log(freight_xlsx.parent, target_year, target_month)

        report = build_report(
            freight_xlsx,
            trip_log=trip_log,
            config=TransportCostConfig(),
        )
        out_dir = Config.ensure_output_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = f"transport_cost_cargue_{month_slug(target_month)}_{target_year}"
        paths = {
            "html": out_dir / f"{stem}.html",
            "md": out_dir / f"{stem}.md",
            "xlsx": out_dir / f"{stem}.xlsx",
        }
        paths["html"].write_text(render_html(report), encoding="utf-8")
        paths["md"].write_text(render_markdown(report), encoding="utf-8")
        export_xlsx(report, paths["xlsx"])
    except ValueError as exc:
        return {
            "type": "error",
            "id": cache_id,
            "error": f"Error generando costo real de transporte: {exc}",
        }
    except Exception:  # noqa: BLE001
        logger.exception("bi transport cost report failed")
        return {
            "type": "error",
            "id": cache_id,
            "error": (
                "Error generando costo real de transporte. "
                "Revise el periodo, el workbook de flete o los logs del servidor."
            ),
        }

    month_name = MONTH_NAMES_ES.get(target_month, str(target_month))
    summary = report.get("summary") or {}
    primary = paths[fmt_norm]
    message = (
        f"Costo real de transporte {month_name} {target_year}: "
        f"{format_cop(summary.get('total_cost_real'))} = "
        f"{format_pct(summary.get('pct_ventas_real'))} de las ventas; "
        f"cobertura flete {format_pct(summary.get('cobertura_real_pct'))}. "
        f"Base 12m: {format_pct(summary.get('pct_ventas_12m'))}."
    )
    payload: Dict[str, Any] = {
        "type": "transport_cost",
        "id": cache_id,
        "text": message,
        "message": message,
        "status_text": (
            f"✓ Costo real de transporte {month_name} {target_year}: "
            f"{format_cop(summary.get('total_cost_real'))} "
            f"({format_pct(summary.get('pct_ventas_real'))} ventas) "
            f"({primary.name})"
        ),
        "path": str(primary),
        "format": fmt_norm,
        "year": target_year,
        "month": target_month,
        "filename": primary.name,
        "files": [
            {"format": kind, "filename": paths[kind].name}
            for kind in ("html", "xlsx", "md")
        ],
        "summary": {
            "total_cost_real": summary.get("total_cost_real"),
            "pct_ventas_real": summary.get("pct_ventas_real"),
            "pct_ventas_12m": summary.get("pct_ventas_12m"),
            "cobertura_real_pct": summary.get("cobertura_real_pct"),
            "total_days": summary.get("total_days"),
            "days_source_counts": summary.get("days_source_counts", {}),
        },
    }
    return _strip_flask_download(payload, payload)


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


def sql_requires_document_exclusion(sql: str) -> bool:
    """True when SQL touches ``banco_datos`` (document/sales fact table)."""
    return bool(sql and _BANCO_DATOS_RE.search(str(sql)))


def canonical_document_filter_sql() -> str:
    """``DocumentosCodigo NOT IN (...)`` using kernel canonical codes."""
    return f"DocumentosCodigo NOT IN ({excluded_document_sql_in_list()})"


def _tsql_not_in_generator():
    """TSQL generator that emits ``col NOT IN (...)`` (incl. subquery form)."""
    from sqlglot import exp
    from sqlglot.dialects.tsql import TSQL

    class _TsqlNotInGenerator(TSQL.Generator):
        def not_sql(self, expression: exp.Not) -> str:
            this = expression.this
            if isinstance(this, exp.In):
                lhs = str(self.sql(this, "this"))
                query = this.args.get("query")
                if query is not None:
                    return f"{lhs} NOT IN {self.sql(query)}"
                return f"{lhs} NOT IN ({self.expressions(this, flat=True)})"
            return str(super().not_sql(expression))

    return _TsqlNotInGenerator()


def _render_tsql(node: Any) -> str:
    return str(_tsql_not_in_generator().generate(node))


def _parse_tsql(sql: str) -> Any:
    import sqlglot

    return sqlglot.parse_one(str(sql), read=_TSQL_DIALECT)


def _is_banco_table(node: Any) -> bool:
    from sqlglot import exp

    return isinstance(node, exp.Table) and (node.name or "").lower() == "banco_datos"


def _banco_table_nodes(tree: Any) -> list[Any]:
    from sqlglot import exp

    return [node for node in tree.find_all(exp.Table) if _is_banco_table(node)]


def _direct_string_values(in_expr: Any) -> set[str] | None:
    """Immediate ``IN`` list string literals, or ``None`` if any element is not.

    Only top-level list elements count — nested functions, parens, or other
    expressions are rejected even when they contain string literals inside.
    Case-sensitive: values are taken exactly as written (no collation folding).
    """
    from sqlglot import exp

    if in_expr.args.get("query") is not None:
        return None
    expressions = list(in_expr.expressions or [])
    if not expressions:
        return None
    values: set[str] = set()
    for item in expressions:
        if not isinstance(item, exp.Literal) or not item.is_string:
            return None
        values.add(item.this)
    return values


def _sqlglot_ident_key(node: Any) -> tuple[str, bool] | None:
    """Exact sqlglot identifier key ``(this, quoted)`` — no strip/lower/casefold.

    Ownership compares identifiers as sqlglot represents them so quoting and
    case are preserved. ``TableAlias`` unwraps to its ``Identifier``.
    """
    from sqlglot import exp

    if node is None:
        return None
    if isinstance(node, exp.Identifier):
        return (node.this, bool(node.args.get("quoted")))
    if isinstance(node, exp.TableAlias):
        return _sqlglot_ident_key(node.this)
    return None


def _banco_source_qualifier_key(table_node: Any) -> tuple[str, bool] | None:
    """Effective alias key for this physical ``banco_datos`` source.

    Explicit ``AS`` aliases win; otherwise the bare table Identifier is used.
    """
    alias = table_node.args.get("alias")
    if alias is not None:
        key = _sqlglot_ident_key(alias)
        if key is not None:
            return key
    key = _sqlglot_ident_key(table_node.this)
    if key is not None:
        return key
    name = getattr(table_node, "name", None)
    if isinstance(name, str) and name:
        return (name, False)
    return ("banco_datos", False)


def _documentos_column_owned_by_source(column: Any, table_node: Any) -> bool:
    """True when ``DocumentosCodigo`` refers to ``table_node``, not an outer alias.

    Qualified columns must match the source's effective alias Identifier exactly
    (same ``this`` and ``quoted``). Unqualified columns are accepted only for
    the single-table, join-free wrap shape the caller already requires — local
    ownership is then unambiguous. Never trusts outer/unrelated aliases.
    """
    from sqlglot import exp

    if not isinstance(column, exp.Column):
        return False
    name_node = column.this
    if isinstance(name_node, exp.Identifier):
        if name_node.this != "DocumentosCodigo":
            return False
    elif (getattr(column, "name", None) or "") != "DocumentosCodigo":
        return False
    qualifier_node = column.args.get("table")
    if qualifier_node is None:
        return True
    expected = _banco_source_qualifier_key(table_node)
    actual = _sqlglot_ident_key(qualifier_node)
    return expected is not None and actual is not None and expected == actual


def _is_safe_banco_wrap_source(node: Any) -> bool:
    """True when ``node`` is the FROM source of a canonical exclusion wrap.

    Trust only an immediate top-level ``DocumentosCodigo NOT IN (...)`` conjunct
    that belongs to this exact physical source, whose exclusion list is entirely
    string literals covering every canonical code. Outer / unrelated aliases,
    nested expressions, functions, and subqueries are never trusted — financial
    correctness fails closed.
    """
    from sqlglot import exp

    if not _is_banco_table(node):
        return False
    if node.db or node.catalog:
        return False
    parent = node.parent
    if not isinstance(parent, exp.From):
        return False
    select = parent.parent
    if not isinstance(select, exp.Select):
        return False
    # Must be a derived-table wrap, not an outer WHERE-only filter (OR can leak).
    select_parent = select.parent
    if not isinstance(select_parent, (exp.Subquery, exp.Paren, exp.Alias)):
        return False

    exprs = select.expressions
    if not (len(exprs) == 1 and isinstance(exprs[0], exp.Star)):
        return False
    if select.args.get("joins"):
        return False
    where = select.args.get("where")
    if where is None:
        return False

    required = set(CANONICAL_EXCLUDED_DOCUMENT_CODES)

    # Require DocumentosCodigo NOT IN (...) as a top-level AND conjunct — not
    # buried under OR that could bypass the exclusion.
    where_this = where.this
    conjuncts: list[Any] = []

    def _collect_and(part: Any) -> None:
        if isinstance(part, exp.And):
            _collect_and(part.left)
            _collect_and(part.right)
        else:
            conjuncts.append(part)

    _collect_and(where_this)

    for conj in conjuncts:
        if not (isinstance(conj, exp.Not) and isinstance(conj.this, exp.In)):
            continue
        in_expr = conj.this
        target = in_expr.this
        if not _documentos_column_owned_by_source(target, node):
            continue
        # Reject subquery form inside the wrap itself; wrap uses literals.
        if in_expr.args.get("query") is not None:
            continue
        lit_codes = _direct_string_values(in_expr)
        if lit_codes is not None and required.issubset(lit_codes):
            return True
    return False


def _make_banco_exclusion_wrap(table_alias: Any | None = None) -> Any:
    """Build a canonical exclusion derived table with a structural alias.

    ``table_alias`` is an ``exp.TableAlias`` copied onto the wrap, or ``None``
    for the default ``banco_datos`` alias. Alias text is never interpolated into
    SQL strings (quoted / bracketed / reserved aliases would ParseError).
    """
    import sqlglot
    from sqlglot import exp

    codes = excluded_document_sql_in_list()
    wrap = sqlglot.parse_one(
        f"(SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN ({codes})) "
        f"AS banco_datos",
        read=_TSQL_DIALECT,
    )
    if table_alias is not None:
        wrap.set("alias", table_alias.copy())
    else:
        wrap.set("alias", exp.TableAlias(this=exp.to_identifier("banco_datos")))
    return wrap


def verify_canonical_document_exclusions(sql: str) -> bool:
    """Return True when every ``banco_datos`` table source is wrap-filtered.

    Uses a T-SQL AST (sqlglot): comments are ignored, SELECT-list
    ``banco_datos.Column`` refs are not table sources, and each physical
    ``banco_datos`` table must individually sit inside a canonical
    ``(SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN (...))`` wrap.
    Database-qualified names and unparseable SQL fail closed.
    """
    if not sql_requires_document_exclusion(sql):
        return True
    try:
        tree = _parse_tsql(sql)
    except Exception:
        return False

    tables = _banco_table_nodes(tree)
    if not tables:
        # Word match without a real table source (comment / SELECT qualifier).
        return False
    for table in tables:
        if table.db or table.catalog:
            return False
        if not _is_safe_banco_wrap_source(table):
            return False
    return True


def apply_canonical_document_exclusion(sql: str) -> str:
    """Wrap every ``banco_datos`` table source with canonical exclusions.

    T-SQL AST rewrite: preserves business predicates (literal ``NOT IN``,
    subquery ``NOT IN (SELECT ...)``, ``<>``, AND/OR trees) unchanged aside
    from dialect-normal formatting. Comments are not treated as sources.
    Database-qualified ``banco_datos`` refs are left untouched so verification
    fails closed. SELECT-list ``banco_datos.Column`` refs are not wrapped.
    Quoted / bracketed table aliases are preserved structurally via
    ``exp.TableAlias.copy()`` — never string-interpolated.
    """
    if not sql or not sql_requires_document_exclusion(sql):
        return sql

    try:
        tree = _parse_tsql(sql)
    except Exception:
        return str(sql)

    tables = _banco_table_nodes(tree)
    if any(table.db or table.catalog for table in tables):
        # Unsupported shape — do not partially rewrite.
        return str(sql)

    targets = [t for t in tables if not _is_safe_banco_wrap_source(t)]
    if not targets:
        return str(sql)

    for table in targets:
        table.replace(_make_banco_exclusion_wrap(table.args.get("alias")))
    return _render_tsql(tree)


def prepare_ask_sql(sql: str, *, engine: Any = None) -> str:
    """Apply and verify document exclusions before any ask execution.

    Fail-closed: document queries without a verifiable per-source canonical
    wrap raise ``DocumentExclusionError``. Canonical exclusions attach at the
    table source; business predicates are never merged/rewritten into literal
    code lists.
    """
    del engine  # kept for call-site compatibility; ask uses source wraps
    text = str(sql).strip()
    if not sql_requires_document_exclusion(text):
        return text

    repaired = apply_canonical_document_exclusion(text)
    if not verify_canonical_document_exclusions(repaired):
        raise DocumentExclusionError(
            "La consulta toca banco_datos sin exclusiones canónicas "
            f"verificadas ({', '.join(CANONICAL_EXCLUDED_DOCUMENT_CODES)})."
        )
    return repaired


def ask_query_timeout_seconds() -> int:
    """Query timeout for BI NL ask (isolated from default report DB timeout)."""
    raw = os.getenv("BI_ASK_QUERY_TIMEOUT", str(_DEFAULT_ASK_QUERY_TIMEOUT_SEC))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = _DEFAULT_ASK_QUERY_TIMEOUT_SEC
    value = max(1, value)
    from business_analyzer.ai.bi_deadline import remaining_seconds

    remaining = remaining_seconds()
    if remaining is not None and remaining > 0:
        value = min(value, max(1, int(remaining)))
    return value


def bi_ask_readonly_enforced() -> bool:
    """Ask path always enforces read-only SQL (not configurable)."""
    return True


def _find_outer_select_index(sql: str) -> Optional[int]:
    """Index of the outermost SELECT (after CTE defs when present)."""
    text = str(sql)
    lower = text.lower()
    if lower.lstrip().startswith("select"):
        return len(text) - len(text.lstrip())
    if not lower.lstrip().startswith("with"):
        return None

    i = 0
    n = len(text)
    depth = 0
    in_str: Optional[str] = None
    while i < n:
        ch = text[i]
        if in_str:
            if ch == in_str:
                # SQL Server doubled quotes escape inside strings.
                if i + 1 < n and text[i + 1] == in_str:
                    i += 2
                    continue
                in_str = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_str = ch
            i += 1
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0 and lower.startswith("select", i):
            # Word boundary: previous char non-identifier.
            prev_ok = i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")
            end = i + 6
            next_ok = end >= n or not (text[end].isalnum() or text[end] == "_")
            if prev_ok and next_ok:
                return i
        i += 1
    return None


def inject_select_top(sql: str, limit: int) -> str:
    """Inject/replace TOP on the outermost SELECT (MSSQL-safe with DISTINCT/CTE).

    Preserves an existing outer TOP when it is already at or below the
    configured cap: ``effective = min(requested_top, cap)``. Larger TOP
    values (and missing TOP) are clamped to ``cap``.
    """
    cap = max(1, int(limit))
    text = str(sql).strip()
    outer = _find_outer_select_index(text)
    if outer is None:
        return text

    head = text[:outer]
    rest = text[outer:]
    existing_top: Optional[int] = None
    top_match = re.match(
        r"(?is)^select(\s+distinct)?\s+top\s*\(?\s*(\d+)\s*\)?\s*",
        rest,
    )
    if top_match:
        existing_top = int(top_match.group(2))
    effective = min(existing_top, cap) if existing_top is not None else cap
    # Strip any existing TOP n / TOP (n) so CTEs and large TOP cannot bypass cap.
    rest = re.sub(
        r"(?is)^select(\s+distinct)?\s+top\s*\(?\s*\d+\s*\)?\s*",
        lambda m: f"SELECT{m.group(1) or ''} ",
        rest,
        count=1,
    )
    if re.match(r"(?is)^select\s+distinct\b", rest):
        rest = re.sub(
            r"(?is)^select\s+distinct\b",
            f"SELECT DISTINCT TOP {effective}",
            rest,
            count=1,
        )
    elif re.match(r"(?is)^select\b", rest):
        rest = re.sub(r"(?is)^select\b", f"SELECT TOP {effective}", rest, count=1)
    return head + rest


def _run_ask_sql(engine: Any, sql: str) -> Any:
    """Execute ask SQL via Database.execute_readonly_query only (no run_sql)."""
    if not is_read_only_sql(sql):
        raise PermissionError("BI ask only allows SELECT/WITH statements.")

    from business_analyzer.ai.bi_deadline import remaining_seconds

    remaining = remaining_seconds()
    if remaining is not None and remaining <= 0:
        raise TimeoutError("deadline")
    timeout = ask_query_timeout_seconds()
    db = getattr(engine, "db", None) or getattr(engine, "_db", None)
    if db is None or not hasattr(db, "execute_readonly_query"):
        raise RuntimeError(
            "BI ask requires Database.execute_readonly_query on the Vanna "
            "engine (engine.db); unrestricted run_sql fallback is disabled."
        )

    rows = db.execute_readonly_query(sql, timeout=timeout)
    try:
        import pandas as pd

        return pd.DataFrame(rows or [])
    except Exception:  # noqa: BLE001
        return rows


def _attach_database_to_vanna(vn: Any, db: Any) -> None:
    """Wire the shared Database onto a Vanna engine for the BI ask path."""
    if db is None:
        raise RuntimeError("BI ask: get_database() returned None")
    if not hasattr(db, "execute_readonly_query"):
        raise RuntimeError(
            "BI ask: Database missing execute_readonly_query; "
            "cannot enforce read-only execution"
        )
    vn.db = db
    vn._db = db
    # Keep project run_sql bound for non-ask callers; ask never uses it.
    if hasattr(vn, "_ensure_project_run_sql"):
        vn._ensure_project_run_sql()
    elif not getattr(vn, "run_sql_is_set", False):

        def _run(sql: str, **_kwargs: Any) -> Any:
            return db.execute_query(sql)

        vn.run_sql = _run
        vn.run_sql_is_set = True


def _get_vanna() -> Any:
    global _vanna_instance
    with _vanna_lock:
        if _vanna_instance is not None:
            return _vanna_instance
        if _vanna_factory is not None:
            # Test/prod hook: factory must attach engine.db with
            # execute_readonly_query (ask refuses unrestricted run_sql).
            _vanna_instance = _vanna_factory()
            return _vanna_instance
        # Lazy import of the live EnhancedAIVanna entry (heavy).
        from vanna_grok import EnhancedAIVanna

        vn = EnhancedAIVanna()
        # Connect + train are owned by vanna_grok.main; for BFF ask we wire
        # Database explicitly so _run_ask_sql can require read-only execution.
        from business_analyzer.core.db_factory import get_database

        _attach_database_to_vanna(vn, get_database(reuse=True))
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


def _frame_row_count(frame: Any, *, fallback: int) -> int:
    try:
        import pandas as pd

        if isinstance(frame, pd.DataFrame):
            return int(len(frame))
    except Exception:  # noqa: BLE001
        pass
    return int(fallback)


def _refusal_message(question: str) -> str:
    from business_analyzer.ai.deterministic_sql import clarification

    return clarification(question) or (
        "No puedo responder esa pregunta con los cálculos soportados. "
        "Indique un periodo cerrado, una sucursal o una métrica explícita."
    )


def _vendor_name_refusal(question: str, engine: Any) -> str | None:
    """Validate that an explicit vendor name identifies one vendor code."""
    if "vendedor" not in (question or "").lower():
        return None
    try:
        from business_analyzer.ai.deterministic_sql import build_query_plan

        plan = build_query_plan(question)
    except Exception:  # noqa: BLE001
        return None
    if plan is None:
        return None
    names = [item.value for item in plan.filters if item.kind == "vendor_name"]
    if not names:
        return None
    db = getattr(engine, "db", None)
    execute = getattr(db, "execute_readonly_query", None)
    if not callable(execute) or not plan.periods:
        return None
    name = names[0].replace("'", "''")
    period = plan.periods[0]
    from depotru_kernel.documents import excluded_document_sql_in_list

    lookup = (
        "SELECT COUNT(DISTINCT CONVERT(varchar(40), vendedor_codigo)) AS n "
        "FROM banco_datos WHERE "
        f"Fecha >= '{period.start}' AND Fecha < '{period.end}' "
        "AND UPPER(LTRIM(RTRIM(COALESCE(VendedorFactura, '')))) = "
        f"'{name}' AND DocumentosCodigo NOT IN "
        f"({excluded_document_sql_in_list()})"
    )
    try:
        rows = execute(lookup, timeout=15)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        return None
    try:
        count = int(next(iter(rows[0].values())))
    except (TypeError, ValueError):
        return None
    if count == 1:
        return None
    return "No se pudo identificar un único vendedor con ese nombre en el periodo."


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
        return _finish_ask(
            q,
            {
                "type": "error",
                "id": ask_id,
                "error": "Escribe una pregunta de negocio.",
                "ok": False,
                "failure_kind": "ambiguous",
            },
        )

    from business_analyzer.ai.capability import preflight_question

    preflight = preflight_question(q)
    if preflight is not None:
        return _finish_ask(q, {**preflight, "id": ask_id})

    engine = vn if vn is not None else _get_vanna()
    vendor_error = _vendor_name_refusal(q, engine)
    if vendor_error is not None:
        return _finish_ask(
            q,
            {
                "type": "error",
                "id": ask_id,
                "error": vendor_error,
                "ok": False,
                "failure_kind": "ambiguous",
                "sql": None,
            },
        )
    try:
        from business_analyzer.ai.charts import clear_chart_query_context

        clear_chart_query_context()
        sql = engine.generate_sql(
            question=q, allow_llm_to_see_data=bool(allow_llm_to_see_data)
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("bi ask generate_sql failed")
        from business_analyzer.ai.answer_quality import (
            classify_exception,
            public_message,
        )
        from business_analyzer.ai.deterministic_sql import DeterministicRefusal

        if isinstance(exc, DeterministicRefusal):
            return _finish_ask(
                q,
                {
                    "type": "error",
                    "id": ask_id,
                    "error": exc.message,
                    "ok": False,
                    "failure_kind": exc.failure_kind,
                    "sql": None,
                },
            )
        kind = classify_exception(exc)
        failure = {
            "type": "error",
            "id": ask_id,
            "error": public_message(kind),
            "ok": False,
            "failure_kind": kind,
        }
        provider_failure = getattr(exc, "code", None)
        if isinstance(provider_failure, str):
            failure["provider_failure"] = provider_failure
        return _finish_ask(q, failure)

    if not isinstance(sql, str) or not sql.strip():
        return _finish_ask(
            q,
            {
                "type": "error",
                "id": ask_id,
                "error": _refusal_message(q),
                "ok": False,
                "failure_kind": "unsupported",
                "sql": None,
            },
        )

    looks_like_sql = bool(
        re.search(
            r"\b(select|with|insert|update|delete|drop|alter|create|"
            r"truncate|exec|execute)\b",
            sql,
            flags=re.IGNORECASE,
        )
    )

    if not looks_like_sql:
        return _finish_ask(
            q,
            {
                "type": "error",
                "id": ask_id,
                "error": _refusal_message(q),
                "ok": False,
                "failure_kind": "unsupported",
                "sql": None,
            },
        )

    # Reject writes before document repair so a destructive statement cannot
    # be rewritten into a sales total.
    if not is_read_only_sql(sql):
        return _finish_ask(
            q,
            {
                "type": "error",
                "id": ask_id,
                "error": (
                    "Solo se permiten consultas de lectura (SELECT/WITH). "
                    "La SQL generada fue rechazada."
                ),
                "ok": False,
                "failure_kind": "invalid_sql",
                "sql": None,
            },
        )

    try:
        sql = prepare_ask_sql(sql, engine=engine)
    except DocumentExclusionError as exc:
        logger.warning("bi ask document exclusion rejected: %s", exc)
        return _finish_ask(
            q,
            {
                "type": "error",
                "id": ask_id,
                "error": str(exc),
                "ok": False,
                "failure_kind": "invalid_sql",
                "sql": None,
            },
        )

    display_sql = inject_select_top(sql, row_limit)
    execution_sql = inject_select_top(sql, row_limit + 1)

    try:
        df = _run_ask_sql(engine, execution_sql)
    except Exception as exc:  # noqa: BLE001
        logger.exception("bi ask run_sql failed")
        from business_analyzer.ai.answer_quality import (
            classify_exception,
            public_message,
        )

        kind = classify_exception(exc)
        failure = {
            "type": "error",
            "id": ask_id,
            "error": public_message(kind),
            "ok": False,
            "failure_kind": kind,
            "sql": display_sql,
        }
        provider_failure = getattr(exc, "code", None)
        if isinstance(provider_failure, str):
            failure["provider_failure"] = provider_failure
        return _finish_ask(q, failure)

    columns, rows = _dataframe_to_rows(df, limit=row_limit)
    total = _frame_row_count(df, fallback=len(rows))
    truncated = total > row_limit

    return _finish_ask(
        q,
        {
            "type": "df",
            "id": ask_id,
            "ok": True,
            "sql": display_sql,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "row_limit": int(row_limit),
            "total_row_count": None if truncated else total,
            "truncated": truncated,
        },
    )


def _finish_ask(question: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Attach the Spanish envelope and counters. No row values are recorded."""
    from business_analyzer.ai.answer_quality import present_answer
    from business_analyzer.ai.bi_telemetry import increment

    increment("ask_total")
    if payload.get("ok") is False or payload.get("type") == "error":
        increment("ask_failure")
    return cast(Dict[str, Any], present_answer(question, payload))
