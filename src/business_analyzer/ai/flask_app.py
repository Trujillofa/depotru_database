"""
Vanna Flask app with cache-backed raw DataFrames for smart chart generation.

The stock VannaFlaskApp caches only the formatted display DataFrame from run_sql.
Chart generation runs in a separate HTTP request, so thread-local chart context
is lost under Waitress. This subclass stores df_raw in the query cache and always
builds charts from numeric data instead of stale LLM plotly code.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional

import flask
import pandas as pd
from flask import Response, jsonify, send_from_directory
from vanna.legacy.flask import VannaFlaskApp
from vanna.legacy.flask.assets import html_content, js_content

from business_analyzer.ai.answer_quality import classify_exception, public_message
from business_analyzer.ai.charts import (
    build_plotly_code,
    build_smart_figure,
    clear_chart_query_context,
    fig_to_browser_json,
)
from business_analyzer.ai.formatting import coerce_chart_dataframe
from business_analyzer.ai.recommended_reports import (
    inject_recommended_reports_ui,
    recommended_reports_payload,
)

_MANAGER_REPORT_JS_SNIPPET = (
    'if(n.type==="manager_report"){'
    'Se({type:"text",id:n.id,text:n.text||""});'
    'n.download_url&&window.open(n.download_url,"_blank");return;}'
    'if(Se(n),n.type!=="sql")return;'
)

_MANAGER_REPORT_JS_SNIPPET_E = (
    'if(E.type==="manager_report"){'
    'Se({type:"text",id:E.id,text:E.text||""});'
    'E.download_url&&window.open(E.download_url,"_blank");return;}'
    'if(Se(E),E.type!=="sql")return;'
)


def _replace_route_view(flask_app, path: str, methods: list[str], view_func) -> None:
    """Swap the handler for an existing Flask route (keeps endpoint name)."""
    for rule in flask_app.url_map.iter_rules():
        if rule.rule != path:
            continue
        if not set(methods).issubset(rule.methods):
            continue
        flask_app.view_functions[rule.endpoint] = view_func
        return
    raise RuntimeError(f"No Flask route found for {path} {methods}")


def manager_report_download_path(file_path: Optional[str]) -> Optional[str]:
    """Map a finished report to an unguessable artifact URL.

    A path that does not exist yet keeps the friendly name so callers can
    render a label. A file on disk is copied before the URL is returned.
    """
    if not file_path:
        return None
    source = Path(file_path)
    if not source.is_file():
        return f"/reports/{source.name}"
    from business_analyzer.ai.bi_artifacts import publish_immutable_report

    published = publish_immutable_report(
        source, report_type="report", owner=None, request_id=None
    )
    artifact_id = published["artifact_id"]
    token = published["token"]
    return f"/reports/{artifact_id}?t={token}"


def manager_report_status_text(result: Dict[str, Any]) -> str:
    """One-line sidebar status; full narrative stays in ``text`` for the chat."""
    from business_analyzer.ai.recommended_reports import MONTH_NAMES_ES

    year = result.get("year")
    month = result.get("month")
    fmt = str(result.get("format") or "html").upper()
    month_name = MONTH_NAMES_ES.get(month, str(month))
    filename = Path(result["path"]).name if result.get("path") else None
    if filename:
        return f"✓ Informe {fmt} listo — {month_name} {year} ({filename})"
    return f"✓ Informe {fmt} — {month_name} {year}"


def kpi_board_status_text(result: Dict[str, Any]) -> str:
    iso_year = result.get("iso_year")
    iso_week = result.get("iso_week")
    start_date = result.get("start_date")
    end_date = result.get("end_date")
    filename = Path(result["path"]).name if result.get("path") else None
    if filename:
        return (
            f"✓ KPI board listo — semana {iso_week} {iso_year} "
            f"({start_date} a {end_date}, {filename})"
        )
    return f"✓ KPI board — semana {iso_week} {iso_year}"


def kpi_board_api_payload(result: Dict[str, Any], cache_id: str) -> Dict[str, Any]:
    status = result.get("status")
    if status == "error":
        return {
            "type": "error",
            "id": cache_id,
            "error": result.get("message", "Error generando KPI board"),
        }
    return {
        "type": "kpi_board",
        "id": cache_id,
        "text": result.get("message", ""),
        "status_text": kpi_board_status_text(result),
        "download_url": manager_report_download_path(result.get("path")),
        "format": result.get("format", "markdown"),
        "iso_year": result.get("iso_year"),
        "iso_week": result.get("iso_week"),
        "start_date": result.get("start_date"),
        "end_date": result.get("end_date"),
    }


def rotacion_status_text(result: Dict[str, Any]) -> str:
    as_of = result.get("as_of_date")
    filename = Path(result["path"]).name if result.get("path") else None
    if filename:
        return f"✓ Rotación de existencias lista — {as_of} ({filename})"
    return f"✓ Rotación de existencias — {as_of}"


def rotacion_api_payload(result: Dict[str, Any], cache_id: str) -> Dict[str, Any]:
    status = result.get("status")
    if status == "error":
        return {
            "type": "error",
            "id": cache_id,
            "error": result.get("message", "Error generando rotación de existencias"),
        }
    return {
        "type": "rotacion",
        "id": cache_id,
        "text": result.get("message", ""),
        "status_text": rotacion_status_text(result),
        "download_url": manager_report_download_path(result.get("path")),
        "format": result.get("format", "html"),
        "as_of_date": result.get("as_of_date"),
        "demand_mode": result.get("demand_mode"),
        "insights_count": result.get("insights_count"),
    }


def cartera_status_text(result: Dict[str, Any]) -> str:
    as_of = result.get("as_of_date")
    filename = Path(result["path"]).name if result.get("path") else None
    if filename:
        return f"✓ Cartera / aging lista — {as_of} ({filename})"
    return f"✓ Cartera / aging — {as_of}"


def cartera_api_payload(result: Dict[str, Any], cache_id: str) -> Dict[str, Any]:
    status = result.get("status")
    if status == "error":
        return {
            "type": "error",
            "id": cache_id,
            "error": result.get("message", "Error generando cartera / aging"),
        }
    return {
        "type": "cartera",
        "id": cache_id,
        "text": result.get("message", ""),
        "status_text": cartera_status_text(result),
        "download_url": manager_report_download_path(result.get("path")),
        "format": result.get("format", "html"),
        "as_of_date": result.get("as_of_date"),
        "insights_count": result.get("insights_count"),
    }


def invoice_summary_status_text(result: Dict[str, Any]) -> str:
    filename = Path(result["path"]).name if result.get("path") else None
    customer = result.get("customer_name") or "cliente"
    count = result.get("invoice_count") or 0
    if filename:
        return f"✓ Resumen de facturas listo — {customer} ({count} docs, {filename})"
    return f"✓ Resumen de facturas — {customer} ({count} docs)"


def invoice_summary_api_payload(
    result: Dict[str, Any], cache_id: str
) -> Dict[str, Any]:
    status = result.get("status")
    if status == "error":
        return {
            "type": "error",
            "id": cache_id,
            "error": result.get("message", "Error generando resumen de facturas"),
        }
    return {
        "type": "invoice_summary",
        "id": cache_id,
        "text": result.get("message", ""),
        "status_text": invoice_summary_status_text(result),
        "download_url": manager_report_download_path(result.get("path")),
        "format": result.get("format", "html"),
        "invoice_count": result.get("invoice_count"),
        "customer_name": result.get("customer_name"),
        "missing": result.get("missing") or [],
    }


def brand_report_status_text(result: Dict[str, Any]) -> str:
    brand = result.get("brand") or "Marca"
    start = result.get("start_date")
    end = result.get("end_date")
    data_end = result.get("data_end")
    if start and end:
        label = f"Informe de marca {brand} {start} a {end}"
    else:
        label = f"Informe de marca {brand} {result.get('year') or ''}".strip()
    if data_end and end and data_end != end:
        label += f" (datos al {data_end})"
    filename = Path(result["path"]).name if result.get("path") else None
    if filename:
        return f"✓ {label} ({filename})"
    return f"✓ {label}"


def brand_report_api_payload(result: Dict[str, Any], cache_id: str) -> Dict[str, Any]:
    if result.get("status") == "error":
        return {
            "type": "error",
            "id": cache_id,
            "error": result.get("message", "Error generando informe de marca"),
        }
    return {
        "type": "brand_report",
        "id": cache_id,
        "text": result.get("message", ""),
        "status_text": brand_report_status_text(result),
        "download_url": manager_report_download_path(result.get("path")),
        "format": result.get("format", "html"),
        "brand": result.get("brand"),
        "year": result.get("year"),
        "start_date": result.get("start_date"),
        "end_date": result.get("end_date"),
        "data_start": result.get("data_start"),
        "data_end": result.get("data_end"),
        "as_of": result.get("as_of"),
    }


def manager_report_api_payload(result: Dict[str, Any], cache_id: str) -> Dict[str, Any]:
    """Serialize a manager report routing result for the Vanna web UI."""
    status = result.get("status")
    if status == "needs_period":
        return {
            "type": "text",
            "id": cache_id,
            "text": result.get("message", ""),
        }
    if status == "error":
        return {
            "type": "error",
            "id": cache_id,
            "error": result.get("message", "Error generando informe"),
        }

    return {
        "type": "manager_report",
        "id": cache_id,
        "text": result.get("message", ""),
        "status_text": manager_report_status_text(result),
        "download_url": manager_report_download_path(result.get("path")),
        "format": result.get("format"),
        "year": result.get("year"),
        "month": result.get("month"),
        "summary": result.get("summary", {}),
        "record_count": result.get("record_count", 0),
    }


def patched_vanna_js_content() -> str:
    """Inject manager-report handling into the bundled Vanna chat client."""
    patched: str = js_content.replace(
        'if(Se(n),n.type!=="sql")return;',
        _MANAGER_REPORT_JS_SNIPPET,
    )
    patched = patched.replace(
        'if(Se(E),E.type!=="sql")return;',
        _MANAGER_REPORT_JS_SNIPPET_E,
    )
    truncated_js = (
        'if(R.truncated)Se({type:"text",id:R.id,text:R.warning||'
        '"La respuesta está truncada y no representa el conjunto completo de filas."});'
    )
    patched = patched.replace(
        'const R=await Pe("run_sql","GET",{id:r});if(Se(R),R.type==="df")',
        'const R=await Pe("run_sql","GET",{id:r});'
        + truncated_js
        + 'if(Se(R),R.type==="df")',
    )
    truncated_js_t = (
        'if(T.truncated)Se({type:"text",id:T.id,text:T.warning||'
        '"La respuesta está truncada y no representa el conjunto completo de filas."});'
    )
    patched = patched.replace(
        'const T=await Pe("run_sql","GET",{id:E.id});if(Se(T),T.type!=="df")return;',
        'const T=await Pe("run_sql","GET",{id:E.id});'
        + truncated_js_t
        + 'if(Se(T),T.type!=="df")return;',
    )
    return patched


class SmartVannaFlaskApp(VannaFlaskApp):
    """VannaFlaskApp that caches raw query results for deterministic charts."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._patch_chart_routes()
        self._patch_manager_report_routes()
        self._patch_plotly_cdn()

    def _patch_plotly_cdn(self) -> None:
        """Use a maintained Plotly.js build instead of deprecated plotly-latest."""
        patched_html = inject_recommended_reports_ui(
            html_content.replace(
                "https://cdn.plot.ly/plotly-latest.min.js",
                "https://cdn.plot.ly/plotly-2.35.2.min.js",
            )
        )

        @self.flask_app.route("/health")
        def health():
            """Lightweight JSON health check (the catch-all serves HTML)."""
            return jsonify({"status": "ok"})

        @self.flask_app.route("/", defaults={"path": ""})
        @self.flask_app.route("/<path:path>")
        def smart_index(path: str = ""):
            if self.index_html_path:
                import os

                from flask import send_from_directory

                directory = os.path.dirname(self.index_html_path)
                filename = os.path.basename(self.index_html_path)
                return send_from_directory(directory=directory, path=filename)
            return patched_html

        for route in ("/", "/<path:path>"):
            try:
                _replace_route_view(self.flask_app, route, ["GET"], smart_index)
            except RuntimeError:
                pass

    def _patch_assets_js(self) -> None:
        """Serve Vanna JS with manager-report chat handling."""

        @self.flask_app.route("/assets/<path:filename>")
        def proxy_assets_patched(filename: str):
            if self.assets_folder:
                return send_from_directory(self.assets_folder, filename)

            from vanna.legacy.flask.assets import css_content

            if ".css" in filename:
                return Response(css_content, mimetype="text/css")

            if ".js" in filename:
                return Response(patched_vanna_js_content(), mimetype="text/javascript")

            return "File not found", 404

        _replace_route_view(
            self.flask_app, "/assets/<path:filename>", ["GET"], proxy_assets_patched
        )

    def _patch_manager_report_routes(self) -> None:
        vn = self.vn
        cache = self.cache
        requires_auth = self.requires_auth
        allow_llm = self.allow_llm_to_see_data

        @requires_auth
        def generate_sql(user):
            clear_chart_query_context()
            question = flask.request.args.get("question")
            if question is None:
                return jsonify({"type": "error", "error": "No question provided"})

            cache_id = cache.generate_id(question=question)
            from business_analyzer.ai.capability import preflight_question

            preflight = preflight_question(question)
            if preflight is not None:
                cache.set(id=cache_id, field="question", value=question)
                return jsonify({**preflight, "id": cache_id})

            try:
                sql = vn.generate_sql(
                    question=question, allow_llm_to_see_data=allow_llm
                )
            except Exception as exc:  # noqa: BLE001
                from business_analyzer.ai.answer_quality import (
                    classify_exception,
                    public_message,
                )
                from business_analyzer.ai.deterministic_sql import DeterministicRefusal

                if isinstance(exc, DeterministicRefusal):
                    kind = exc.failure_kind
                    error = exc.message
                else:
                    kind = classify_exception(exc)
                    error = public_message(kind)
                payload = {
                    "type": "error",
                    "id": cache_id,
                    "ok": False,
                    "failure_kind": kind,
                    "error": error,
                    "sql": None,
                }
                provider_failure = getattr(exc, "code", None)
                if isinstance(provider_failure, str):
                    payload["provider_failure"] = provider_failure
                cache.set(id=cache_id, field="question", value=question)
                return jsonify(payload)
            report_result = (
                vn.pop_manager_report_result()
                if hasattr(vn, "pop_manager_report_result")
                else None
            )
            if report_result is not None:
                cache.set(id=cache_id, field="question", value=question)
                cache.set(id=cache_id, field="manager_report", value=report_result)
                return jsonify(manager_report_api_payload(report_result, cache_id))

            cache.set(id=cache_id, field="question", value=question)
            if not sql or not str(sql).strip():
                from business_analyzer.ai.deterministic_sql import clarification

                return jsonify(
                    {
                        "type": "error",
                        "id": cache_id,
                        "ok": False,
                        "failure_kind": "unsupported",
                        "sql": None,
                        "error": clarification(question)
                        or (
                            "No puedo responder esa pregunta con los cálculos "
                            "soportados. Indique un periodo cerrado, una sucursal "
                            "o una métrica explícita."
                        ),
                    }
                )
            cache.set(id=cache_id, field="sql", value=sql)

            if vn.is_sql_valid(sql=sql):
                return jsonify(
                    {
                        "type": "sql",
                        "id": cache_id,
                        "text": sql,
                    }
                )
            return jsonify(
                {
                    "type": "text",
                    "id": cache_id,
                    "text": sql,
                }
            )

        @requires_auth
        def generate_report(user):
            question = flask.request.args.get("question")
            year = flask.request.args.get("year", type=int)
            month = flask.request.args.get("month", type=int)
            fmt = flask.request.args.get("format", "html")
            branch = flask.request.args.get("branch")

            if flask.request.method == "POST":
                body = flask.request.get_json(silent=True) or {}
                question = body.get("question", question)
                year = body.get("year", year)
                month = body.get("month", month)
                fmt = body.get("format", fmt)
                branch = body.get("branch", branch)

            if year is not None:
                year = int(year)
            if month is not None:
                month = int(month)
            fmt = str(fmt or "html").strip().lower()

            cache_id = cache.generate_id(
                question=question, year=year, month=month, format=fmt
            )

            # Explicit year/month/format (catalog clicks) take precedence over NL
            # question parsing so format=pdf is not lost to _parse_report_format.
            if year and month and hasattr(vn, "_build_manager_report"):
                try:
                    from business_analyzer.analysis.manager_report.helpers import (
                        BRANCH_SLUGS,
                    )

                    branch_code = None
                    if branch:
                        branch_key = str(branch).strip().lower().replace("-", "_")
                        branch_code = {
                            slug: code for code, slug in BRANCH_SLUGS.items()
                        }.get(branch_key)
                        if branch_code is None and branch_key.upper() in BRANCH_SLUGS:
                            branch_code = branch_key.upper()
                    result = vn._build_manager_report(
                        year,
                        month,
                        fmt,
                        branch_document_code=branch_code,
                    )
                except Exception as exc:
                    result = {
                        "status": "error",
                        "message": f"Error generando el informe gerencial: {exc}",
                    }
            elif question and hasattr(vn, "route_manager_report_question"):
                result = vn.route_manager_report_question(question)
            else:
                return jsonify(
                    {
                        "type": "error",
                        "error": (
                            "Indica question («informe de mayo 2024») "
                            "o year y month."
                        ),
                    }
                )

            if result is None:
                return jsonify(
                    {
                        "type": "error",
                        "error": "La pregunta no corresponde a un informe gerencial.",
                    }
                )

            cache.set(id=cache_id, field="manager_report", value=result)
            if question:
                cache.set(id=cache_id, field="question", value=question)
            return jsonify(manager_report_api_payload(result, cache_id))

        @requires_auth
        def generate_kpi_board(user):
            iso_year = flask.request.args.get("iso_year", type=int)
            iso_week = flask.request.args.get("iso_week", type=int)

            if flask.request.method == "POST":
                body = flask.request.get_json(silent=True) or {}
                iso_year = body.get("iso_year", iso_year)
                iso_week = body.get("iso_week", iso_week)

            if iso_year is None or iso_week is None:
                return jsonify(
                    {
                        "type": "error",
                        "error": "Indica iso_year e iso_week para el tablero KPI.",
                    }
                )

            iso_year = int(iso_year)
            iso_week = int(iso_week)
            cache_id = cache.generate_id(iso_year=iso_year, iso_week=iso_week)

            try:
                from business_analyzer.reports.kpi_control_board import (
                    build_kpi_board_result,
                )

                result = build_kpi_board_result(
                    iso_year=iso_year,
                    iso_week=iso_week,
                )
            except ValueError as exc:
                result = {"status": "error", "message": str(exc)}
            except Exception as exc:
                result = {
                    "status": "error",
                    "message": f"Error generando KPI control board: {exc}",
                }

            if result.get("status") == "error":
                return jsonify(kpi_board_api_payload(result, cache_id))

            cache.set(id=cache_id, field="kpi_board", value=result)
            return jsonify(kpi_board_api_payload(result, cache_id))

        @requires_auth
        def generate_rotacion(user):
            as_of_date = flask.request.args.get("as_of_date")
            top_n = flask.request.args.get("top_n", type=int)
            demand_mode = flask.request.args.get("demand_mode")
            fmt = flask.request.args.get("format", "html")

            if flask.request.method == "POST":
                body = flask.request.get_json(silent=True) or {}
                as_of_date = body.get("as_of_date", as_of_date)
                top_n = body.get("top_n", top_n)
                demand_mode = body.get("demand_mode", demand_mode)
                fmt = body.get("format", fmt)

            if not as_of_date:
                return jsonify(
                    {
                        "type": "error",
                        "error": "Indica as_of_date (YYYY-MM-DD) para rotación.",
                    }
                )

            top_n = int(top_n) if top_n is not None else 50
            demand_mode = str(demand_mode or "warehouse").strip().lower()
            fmt = str(fmt or "html").strip().lower()
            cache_id = cache.generate_id(
                as_of_date=as_of_date,
                top_n=top_n,
                demand_mode=demand_mode,
                format=fmt,
            )

            try:
                from business_analyzer.reports.rotacion_existencias import (
                    build_rotacion_result,
                )

                result = build_rotacion_result(
                    as_of_date=str(as_of_date),
                    top_n=top_n,
                    demand_mode=demand_mode,
                    fmt=fmt,
                )
            except Exception:
                logging.getLogger(__name__).exception(
                    "generate_rotacion failed as_of=%s fmt=%s", as_of_date, fmt
                )
                result = {
                    "status": "error",
                    "message": (
                        "Error generando rotación de existencias. "
                        "Revise la fecha/formato o los logs del servidor."
                    ),
                }

            if result.get("status") == "error":
                return jsonify(rotacion_api_payload(result, cache_id))

            cache.set(id=cache_id, field="rotacion", value=result)
            return jsonify(rotacion_api_payload(result, cache_id))

        @requires_auth
        def generate_cartera(user):
            as_of_date = flask.request.args.get("as_of_date")
            top_n = flask.request.args.get("top_n", type=int)
            fmt = flask.request.args.get("format", "html")
            dso_days = flask.request.args.get("dso_days", type=int)

            if flask.request.method == "POST":
                body = flask.request.get_json(silent=True) or {}
                as_of_date = body.get("as_of_date", as_of_date)
                top_n = body.get("top_n", top_n)
                fmt = body.get("format", fmt)
                dso_days = body.get("dso_days", dso_days)

            if not as_of_date:
                return jsonify(
                    {
                        "type": "error",
                        "error": "Indica as_of_date (YYYY-MM-DD) para cartera.",
                    }
                )

            top_n = int(top_n) if top_n is not None else 25
            dso_days = int(dso_days) if dso_days is not None else 30
            fmt = str(fmt or "html").strip().lower()
            cache_id = cache.generate_id(
                as_of_date=as_of_date,
                top_n=top_n,
                dso_days=dso_days,
                format=fmt,
                report="cartera",
            )

            try:
                from business_analyzer.reports.cartera_aging import build_cartera_result

                result = build_cartera_result(
                    as_of_date=str(as_of_date),
                    top_n=top_n,
                    dso_days=dso_days,
                    fmt=fmt,
                )
            except Exception:
                logging.getLogger(__name__).exception(
                    "generate_cartera failed as_of=%s fmt=%s", as_of_date, fmt
                )
                result = {
                    "status": "error",
                    "message": (
                        "Error generando cartera / aging. "
                        "Revise la fecha/formato o los logs del servidor."
                    ),
                }

            if result.get("status") == "error":
                return jsonify(cartera_api_payload(result, cache_id))

            cache.set(id=cache_id, field="cartera", value=result)
            return jsonify(cartera_api_payload(result, cache_id))

        @requires_auth
        def generate_invoice_summary(user):
            invoices = flask.request.args.get("invoices")
            fmt = flask.request.args.get("format", "html")
            document_code = flask.request.args.get("document_code")

            if flask.request.method == "POST":
                body = flask.request.get_json(silent=True) or {}
                invoices = body.get("invoices", invoices)
                fmt = body.get("format", fmt)
                document_code = body.get("document_code", document_code)

            if isinstance(invoices, list):
                invoices_text = " ".join(str(n) for n in invoices)
            else:
                invoices_text = str(invoices or "").strip()

            if not invoices_text:
                return jsonify(
                    {
                        "type": "error",
                        "error": "Pega al menos un número de factura.",
                    }
                )

            fmt = str(fmt or "html").strip().lower()
            code = str(document_code or "").strip().upper() or None
            cache_id = cache.generate_id(
                invoices=invoices_text,
                format=fmt,
                document_code=code or "",
                report="invoice_summary",
            )

            try:
                from business_analyzer.reports.invoice_summary import (
                    build_invoice_summary_result,
                )

                result = build_invoice_summary_result(
                    invoices=invoices_text,
                    document_code=code,
                    fmt=fmt,
                )
            except Exception:
                logging.getLogger(__name__).exception(
                    "generate_invoice_summary failed fmt=%s", fmt
                )
                result = {
                    "status": "error",
                    "message": (
                        "Error generando el resumen de facturas. "
                        "Revise los números o los logs del servidor."
                    ),
                }

            if result.get("status") == "error":
                return jsonify(invoice_summary_api_payload(result, cache_id))

            cache.set(id=cache_id, field="invoice_summary", value=result)
            return jsonify(invoice_summary_api_payload(result, cache_id))

        @self.flask_app.route("/api/v0/brands", methods=["GET"])
        @requires_auth
        def brands(user):
            try:
                from business_analyzer.reports.brand_report import list_brands

                payload = list_brands(limit=200)
            except Exception:
                logging.getLogger(__name__).exception("brands list failed")
                payload = {
                    "brands": [
                        {"value": "SIKA", "label": "Sika"},
                        {"value": "PINTUCO", "label": "Pintuco"},
                    ],
                    "default_brand": "SIKA",
                }
            return jsonify(payload)

        @requires_auth
        def generate_brand_report(user):
            brand = flask.request.args.get("brand")
            year = flask.request.args.get("year", type=int)
            as_of = flask.request.args.get("as_of")
            start_date = flask.request.args.get("start_date")
            end_date = flask.request.args.get("end_date")
            fmt = flask.request.args.get("format", "html")

            if flask.request.method == "POST":
                body = flask.request.get_json(silent=True) or {}
                brand = body.get("brand", brand)
                year = body.get("year", year)
                as_of = body.get("as_of", as_of)
                start_date = body.get("start_date", start_date)
                end_date = body.get("end_date", end_date)
                fmt = body.get("format", fmt)

            if not brand:
                return jsonify(
                    {
                        "type": "error",
                        "error": "Indica la marca para el informe de marca.",
                    }
                )

            try:
                year = int(year) if year not in (None, "") else None
            except (TypeError, ValueError):
                return jsonify({"type": "error", "error": "Año inválido."})

            fmt = str(fmt or "html").strip().lower()
            cache_id = cache.generate_id(
                brand=str(brand),
                year=year,
                as_of=as_of,
                start_date=start_date,
                end_date=end_date,
                format=fmt,
                report="brand",
            )
            try:
                from business_analyzer.reports.brand_report import (
                    build_brand_report_result,
                )

                result = build_brand_report_result(
                    brand=str(brand),
                    year=year,
                    as_of=str(as_of) if as_of else None,
                    start_date=str(start_date) if start_date else None,
                    end_date=str(end_date) if end_date else None,
                    fmt=fmt,
                )
            except Exception:
                logging.getLogger(__name__).exception(
                    "generate_brand_report failed brand=%s range=%s..%s year=%s",
                    brand,
                    start_date,
                    end_date,
                    year,
                )
                result = {
                    "status": "error",
                    "message": (
                        "Error generando informe de marca. "
                        "Revise la marca/periodo o los logs del servidor."
                    ),
                }

            if result.get("status") == "error":
                return jsonify(brand_report_api_payload(result, cache_id))

            return jsonify(brand_report_api_payload(result, cache_id))

        @self.flask_app.route("/api/v0/recommended_reports", methods=["GET"])
        def recommended_reports():
            return jsonify(recommended_reports_payload())

        @self.flask_app.route("/reports/<path:filename>")
        def serve_manager_report(filename: str):
            from flask import request

            from business_analyzer.ai.bi_artifacts import (
                friendly_name,
                resolve_for_token,
            )

            token = request.args.get("t") or ""
            try:
                target = resolve_for_token(Path(filename).name, token)
            except FileNotFoundError:
                return "Not found", 404
            return send_from_directory(
                target.parent,
                target.name,
                download_name=friendly_name(Path(filename).name),
            )

        _replace_route_view(
            self.flask_app, "/api/v0/generate_sql", ["GET"], generate_sql
        )
        self.flask_app.add_url_rule(
            "/api/v0/generate_report",
            endpoint="smart_generate_report",
            view_func=generate_report,
            methods=["GET", "POST"],
        )
        self.flask_app.add_url_rule(
            "/api/v0/generate_kpi_board",
            endpoint="smart_generate_kpi_board",
            view_func=generate_kpi_board,
            methods=["GET", "POST"],
        )
        self.flask_app.add_url_rule(
            "/api/v0/generate_rotacion",
            endpoint="smart_generate_rotacion",
            view_func=generate_rotacion,
            methods=["GET", "POST"],
        )
        self.flask_app.add_url_rule(
            "/api/v0/generate_cartera",
            endpoint="smart_generate_cartera",
            view_func=generate_cartera,
            methods=["GET", "POST"],
        )
        self.flask_app.add_url_rule(
            "/api/v0/generate_invoice_summary",
            endpoint="smart_generate_invoice_summary",
            view_func=generate_invoice_summary,
            methods=["GET", "POST"],
        )
        self.flask_app.add_url_rule(
            "/api/v0/generate_brand_report",
            endpoint="smart_generate_brand_report",
            view_func=generate_brand_report,
            methods=["GET", "POST"],
        )
        self._patch_assets_js()

    def _patch_chart_routes(self) -> None:
        vn = self.vn
        cache = self.cache
        chart_enabled = self.chart
        requires_auth = self.requires_auth
        requires_cache = self.requires_cache

        @requires_auth
        @requires_cache(["sql"])
        def run_sql(user, id: str, sql: str):
            try:
                clear_chart_query_context()
                if hasattr(vn, "_ensure_project_run_sql"):
                    vn._ensure_project_run_sql()
                if not vn.run_sql_is_set:
                    return jsonify(
                        {
                            "type": "error",
                            "error": (
                                "Please connect to a database using vn.connect_to_..."
                                " in order to run SQL queries."
                            ),
                        }
                    )

                query_result = (
                    vn.run_sql_result(sql=sql)
                    if hasattr(vn, "run_sql_result")
                    else None
                )
                if query_result is not None:
                    df_raw = query_result.raw
                    df_display = query_result.display
                else:
                    df_display = vn.run_sql(sql=sql)
                    df_raw = None
                if (df_raw is None or df_raw.empty) and df_display is not None:
                    df_raw = coerce_chart_dataframe(df_display)

                cache.set(id=id, field="df", value=df_display)
                cache.set(id=id, field="df_raw", value=df_raw)
                cache.set(id=id, field="plotly_code", value=None)

                from business_analyzer.core.row_limits import (
                    truncation_warning,
                    vanna_display_row_limit,
                )

                display_limit = vanna_display_row_limit()
                total_source = (
                    df_raw if df_raw is not None and not df_raw.empty else df_display
                )
                total_rows = len(total_source) if total_source is not None else 0
                should_chart = chart_enabled and vn.should_generate_chart(
                    df_raw if df_raw is not None and not df_raw.empty else df_display
                )
                truncated = bool(total_rows > display_limit)

                return jsonify(
                    {
                        "type": "df",
                        "id": id,
                        "df": df_display.head(display_limit).to_json(
                            orient="records", date_format="iso"
                        ),
                        "df_raw": (
                            df_raw.head(display_limit).to_json(
                                orient="records", date_format="iso"
                            )
                            if df_raw is not None and not df_raw.empty
                            else None
                        ),
                        "row_limit": display_limit,
                        "total_row_count": total_rows,
                        "returned_row_count": min(total_rows, display_limit),
                        "truncated": truncated,
                        "warning": (
                            truncation_warning(limit=display_limit, total=total_rows)
                            if truncated
                            else None
                        ),
                        "should_generate_chart": should_chart,
                    }
                )
            except Exception as exc:
                return jsonify(
                    {
                        "type": "sql_error",
                        "error": public_message(classify_exception(exc)),
                    }
                )

        @requires_auth
        @requires_cache(
            ["df", "question", "sql"],
            optional_fields=["df_raw"],
        )
        def generate_plotly_figure(
            user,
            id: str,
            df,
            question: str,
            sql: str,
            df_raw: Optional[pd.DataFrame] = None,
        ):
            chart_instructions = flask.request.args.get("chart_instructions")

            chart_df = df_raw
            if chart_df is None or chart_df.empty:
                chart_df = coerce_chart_dataframe(df)

            try:
                chart_question = question
                if chart_instructions:
                    chart_question = (
                        f"{question}. When generating the chart, use these special "
                        f"instructions: {chart_instructions}"
                    )

                # Deterministic charts only — LLM plotly code plots formatted
                # currency strings on X and row indices (0–30) on Y in the browser.
                code = build_plotly_code(chart_df, question=chart_question) or ""
                cache.set(id=id, field="plotly_code", value=code or None)

                fig = build_smart_figure(
                    chart_df,
                    question=chart_question,
                    dark_mode=False,
                )
                if fig is None:
                    return jsonify(
                        {
                            "type": "error",
                            "error": (
                                "No se pudo generar un gráfico para estos datos. "
                                "Intenta agregar un rango de fechas o más filas."
                            ),
                        }
                    )

                fig_json = fig_to_browser_json(fig)
                cache.set(id=id, field="fig_json", value=fig_json)

                return jsonify(
                    {
                        "type": "plotly_figure",
                        "id": id,
                        "fig": fig_json,
                    }
                )
            except Exception as exc:
                logging.getLogger(__name__).exception("plotly figure failed")
                return jsonify(
                    {"type": "error", "error": public_message(classify_exception(exc))}
                )

        _replace_route_view(self.flask_app, "/api/v0/run_sql", ["GET"], run_sql)
        _replace_route_view(
            self.flask_app,
            "/api/v0/generate_plotly_figure",
            ["GET"],
            generate_plotly_figure,
        )
