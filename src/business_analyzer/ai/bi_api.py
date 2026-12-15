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
# FROM/JOIN/comma table sources only — not ``banco_datos.Column`` in SELECT.
# Handles ``[banco_datos]``, ``"banco_datos"``, optional dbo schema, aliases.
_BANCO_TABLE_REF_RE = re.compile(
    r"(?:"
    r"(?P<kw>\b(?:from|join))\s+"
    r"|"
    r"(?P<comma>,)\s*"
    r")"
    r"(?:(?:\[dbo\]|\"dbo\"|dbo)\s*\.\s*)?"
    r"(?P<table>\[banco_datos\]|\"banco_datos\"|`banco_datos`|banco_datos)"
    r"(?!\s*\.)"
    r"(?:\s+(?:as\s+)?(?P<alias>[A-Za-z_][\w]*))?",
    flags=re.IGNORECASE,
)
# Safe wrap produced by apply_canonical_document_exclusion.
_SAFE_BANCO_WRAP_RE = re.compile(
    r"\(\s*SELECT\s+\*\s+FROM\s+(?:(?:\[dbo\]|\"dbo\"|dbo)\s*\.\s*)?"
    r"(?:\[banco_datos\]|\"banco_datos\"|`banco_datos`|banco_datos)\s+"
    r"WHERE\s+DocumentosCodigo\s+NOT\s+IN\s*\(([^)]*)\)\s*\)",
    flags=re.IGNORECASE,
)
_SQL_RESERVED_ALIAS = frozenset(
    {
        "where",
        "inner",
        "left",
        "right",
        "full",
        "cross",
        "outer",
        "join",
        "on",
        "group",
        "order",
        "having",
        "union",
        "except",
        "intersect",
        "and",
        "or",
        "select",
        "with",
        "as",
    }
)


class DocumentExclusionError(ValueError):
    """Raised when a document/sales query cannot verify canonical exclusions."""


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


def sql_requires_document_exclusion(sql: str) -> bool:
    """True when SQL touches ``banco_datos`` (document/sales fact table)."""
    return bool(sql and _BANCO_DATOS_RE.search(str(sql)))


def canonical_document_filter_sql() -> str:
    """``DocumentosCodigo NOT IN (...)`` using kernel canonical codes."""
    return f"DocumentosCodigo NOT IN ({excluded_document_sql_in_list()})"


def _not_in_codes(fragment: str) -> set[str]:
    codes: set[str] = set()
    for part in fragment.split(","):
        code = part.strip().strip("'\"").upper()
        if code:
            codes.add(code)
    return codes


def _safe_banco_wrap_spans(sql: str) -> list[tuple[int, int]]:
    """Spans of source wraps that include every canonical exclusion code."""
    required = {c.upper() for c in CANONICAL_EXCLUDED_DOCUMENT_CODES}
    spans: list[tuple[int, int]] = []
    for match in _SAFE_BANCO_WRAP_RE.finditer(str(sql)):
        if required.issubset(_not_in_codes(match.group(1))):
            spans.append(match.span())
    return spans


def _inside_spans(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= pos < end for start, end in spans)


def _sqlparse_banco_table_source_count(sql: str) -> Optional[int]:
    """Count FROM/JOIN/comma ``banco_datos`` sources via sqlparse when possible.

    Returns ``None`` when parsing is inconclusive so callers can fail closed
    rather than trust a partial walk. SELECT-list ``banco_datos.Column`` refs
    are not counted as table sources.
    """
    try:
        import sqlparse
        from sqlparse import tokens as T
        from sqlparse.sql import Identifier, IdentifierList, Parenthesis, TokenList
    except Exception:
        return None

    def _strip_ident(name: str) -> str:
        text = (name or "").strip()
        if len(text) >= 2 and (
            (text[0] == "[" and text[-1] == "]")
            or (text[0] == '"' and text[-1] == '"')
            or (text[0] == "`" and text[-1] == "`")
        ):
            return text[1:-1]
        return text

    def _is_banco_name(name: str) -> bool:
        return _strip_ident(name).lower() == "banco_datos"

    count = 0
    seen_ids: set[int] = set()

    def _collect_ident(ident: Identifier) -> None:
        nonlocal count
        ident_id = id(ident)
        if ident_id in seen_ids:
            return
        seen_ids.add(ident_id)
        for tok in ident.tokens:
            if isinstance(tok, Parenthesis):
                _walk(tok)
                return
        real = ident.get_real_name() or ""
        first = str(ident.tokens[0]) if ident.tokens else ""
        if _is_banco_name(real) or _is_banco_name(first):
            count += 1

    def _collect_source(src: object) -> None:
        if isinstance(src, IdentifierList):
            for item in src.get_identifiers():
                if isinstance(item, Identifier):
                    _collect_ident(item)
        elif isinstance(src, Identifier):
            _collect_ident(src)
        elif isinstance(src, Parenthesis):
            _walk(src)

    def _walk(token: object) -> None:
        if not isinstance(token, TokenList):
            return
        tokens = list(token.tokens)
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            val = (tok.value or "").upper() if getattr(tok, "value", None) else ""
            is_from_join = False
            if tok.ttype in (T.Keyword, T.Keyword.DML) or tok.ttype is T.Keyword:
                if val == "FROM" or val == "JOIN" or val.endswith(" JOIN"):
                    is_from_join = True
            if is_from_join:
                j = i + 1
                while j < len(tokens) and tokens[j].is_whitespace:
                    j += 1
                if j < len(tokens):
                    _collect_source(tokens[j])
                    # Skip re-walking the source token; still walk nested parens
                    # via _collect_ident / Parenthesis paths.
                    i = j + 1
                    continue
            if isinstance(tok, Parenthesis):
                _walk(tok)
            elif isinstance(tok, TokenList) and not isinstance(tok, Identifier):
                _walk(tok)
            i += 1

    try:
        statements = sqlparse.parse(str(sql))
    except Exception:
        return None
    if not statements:
        return None
    for stmt in statements:
        _walk(stmt)
    return count


def verify_canonical_document_exclusions(sql: str) -> bool:
    """Return True when every ``banco_datos`` table ref is source-filtered.

    Non-``banco_datos`` SQL is allowed without a document filter. For document
    queries, each ``FROM``/``JOIN``/comma-list ``banco_datos`` must sit inside
    a ``(SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN (<canonical>))``
    wrap — presence of some other ``NOT IN`` list alone is not enough (OR and
    business filters must not be able to bypass exclusions). Fail-closed when
    any bare table ref remains outside a verified wrap, when only SELECT-list
    ``banco_datos.Column`` refs exist (no table source), or when structural
    parsing finds more table sources than verified wraps.
    """
    if not sql_requires_document_exclusion(sql):
        return True
    text = str(sql)
    safe_spans = _safe_banco_wrap_spans(text)
    if not safe_spans:
        return False

    for match in _BANCO_TABLE_REF_RE.finditer(text):
        if not _inside_spans(match.start(), safe_spans):
            return False

    # Structural cross-check: SELECT-list qualifiers must not count as sources,
    # but every real FROM/JOIN/comma source must be covered by a safe wrap.
    structural = _sqlparse_banco_table_source_count(text)
    if structural is None:
        return False
    if structural > len(safe_spans):
        return False
    return True


def apply_canonical_document_exclusion(sql: str) -> str:
    """Wrap every ``banco_datos`` table ref so exclusions apply at row source.

    Preserves existing business predicates (e.g. ``DocumentosCodigo NOT IN
    ('FV')``). Does **not** rewrite or clobber other ``DocumentosCodigo``
    filters. Does **not** treat ``banco_datos.Column`` in the SELECT list as a
    table source. Nested/join/comma-list/OR/quoted queries get a filtered
    subquery per table ref so excluded codes cannot leak through operator
    precedence. Refs already inside a verified wrap are left untouched.
    """
    if not sql or not sql_requires_document_exclusion(sql):
        return sql

    text = str(sql)
    codes = excluded_document_sql_in_list()
    wrap_core = f"(SELECT * FROM banco_datos WHERE DocumentosCodigo NOT IN ({codes}))"
    safe_spans = _safe_banco_wrap_spans(text)

    def _replacement(match: re.Match[str]) -> str:
        keyword = match.group("kw")
        comma = match.group("comma")
        alias_raw = match.group("alias")
        prefix = f"{keyword} " if keyword else f"{comma} "
        if alias_raw and alias_raw.lower() in _SQL_RESERVED_ALIAS:
            # ``FROM banco_datos WHERE`` / ``JOIN ... ON`` / ``, banco_datos WHERE``
            # — reserved token is not an alias; keep it after the wrap.
            return f"{prefix}{wrap_core} AS banco_datos {alias_raw}"
        alias = alias_raw or "banco_datos"
        return f"{prefix}{wrap_core} AS {alias}"

    # Replace outside existing safe wraps, right-to-left, so inner wrap sources
    # stay bare and offsets remain valid.
    matches = [
        m
        for m in _BANCO_TABLE_REF_RE.finditer(text)
        if not _inside_spans(m.start(), safe_spans)
    ]
    for match in reversed(matches):
        text = text[: match.start()] + _replacement(match) + text[match.end() :]
    return text


def prepare_ask_sql(sql: str, *, engine: Any = None) -> str:
    """Apply and verify document exclusions before any ``run_sql``.

    Fail-closed: document queries without a verifiable source-level canonical
    exclusion raise ``DocumentExclusionError``. Engine
    ``_ensure_document_exclusion`` is intentionally skipped here — BI ask uses
    source-level wraps so OR/precedence cannot bypass exclusions (legacy repair
    now merges business codes, but WHERE-only filters are still insufficient).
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
    return max(1, value)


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

    try:
        sql = prepare_ask_sql(sql, engine=engine)
    except DocumentExclusionError as exc:
        logger.warning("bi ask document exclusion rejected: %s", exc)
        return {
            "type": "error",
            "id": ask_id,
            "error": str(exc),
            "ok": False,
            "sql": sql,
        }

    # Mandatory app-level read-only gate (cannot be disabled via env/config).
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

    sql = inject_select_top(sql, row_limit)

    try:
        df = _run_ask_sql(engine, sql)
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
