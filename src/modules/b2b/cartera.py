"""Empresas-legible cartera responses (read-only; R23 display-only).

Two surfaces, both B2B-scope and never public:

- ``cartera_detail_response`` — ONE staff-linked TercerosID: identity
  header, cupo, aging buckets and every open document. Magento resolves
  membership (R3) and only ever passes the member's own TercerosID. The
  storefront shape stays limited to the original AR display fields; the
  enriched credit summary is opt-in and used only by the admin BI tool.
- ``cartera_summary_response`` — client-grain summary across ALL open
  accounts for the platform-admin view (admin sees all debt, member
  never receives this payload from the storefront: the controller gate
  is admin-only).

No credit terms, no reserve, no payment method: R14 stays blocked. An
ERP outage answers ``{"status": "unavailable", ...}`` and nothing else.
Amounts cross the wire only as fixed-point strings (``format_amount``).
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

from modules.b2b.contracts import ErpTimeoutError, ErpUnavailableError, format_amount
from modules.b2b.j3_cartera import (
    build_cartera_credit_balances_sql,
    build_cartera_credit_sales_sql,
    build_cartera_docs_sql,
    build_cartera_header_sql,
    build_cartera_summary_sql,
)
from modules.b2b.j3_customer_quote import parse_terceros_id

logger = logging.getLogger(__name__)

_TIMEOUT_MARKERS = ("timeout", "timed out", "10060")
BUSINESS_TIMEZONE = "America/Bogota"
_CREDIT_SALES_DEFAULT_TIMEOUT_SECONDS = 5


def _business_today() -> date:
    return datetime.now(ZoneInfo(BUSINESS_TIMEZONE)).date()


def _credit_sales_timeout_seconds() -> int:
    raw = os.getenv("B2B_CREDIT_SALES_TIMEOUT", "").strip()
    try:
        value = int(raw) if raw else _CREDIT_SALES_DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        value = _CREDIT_SALES_DEFAULT_TIMEOUT_SECONDS
    return max(1, min(value, 20))


def _run_aux_query(db: Any, sql: str, params: tuple) -> Any:
    """Run an optional enrichment query with a short, retry-free timeout."""
    readonly = getattr(db, "execute_readonly_query", None)
    if callable(readonly):
        return readonly(sql, params, timeout=_credit_sales_timeout_seconds())
    return db.execute_query(sql, params)


SUMMARY_MAX_ROWS_DEFAULT = 200
SUMMARY_MAX_ROWS_CAP = 500

BUCKET_KEYS: tuple[str, ...] = (
    "corriente",
    "vencido_30",
    "vencido_60",
    "vencido_90",
    "vencido_120",
    "vencido_360",
    "vencido_superior",
)
UNKNOWN_DUE_BUCKET = "sin_vencimiento"


# ---------------------------------------------------------------------------
# J3 client (same gate shape as J3CustomerQuoteClient)
# ---------------------------------------------------------------------------


class J3CarteraClient:
    """Live J3 open-AR reads. Requires ``B2B_ERP_MODE=j3``."""

    def __init__(self, db_factory: Optional[Callable[[], Any]] = None) -> None:
        self._db_factory = db_factory

    def cartera_detail(
        self,
        terceros_id: Any,
        *,
        now: Optional[date] = None,
        include_summary: bool = False,
    ) -> dict:
        parsed = parse_terceros_id(terceros_id)
        if parsed is None:
            raise ErpUnavailableError("terceros_id_invalid")
        as_of = now.date() if isinstance(now, datetime) else (now or _business_today())
        result: dict = self._run(
            "j3_unavailable", self._detail, parsed, as_of, include_summary
        )
        return result

    def cartera_summary(self, max_rows: int, *, now: Optional[date] = None) -> list:
        as_of = now.date() if isinstance(now, datetime) else (now or _business_today())
        rows: list = self._run("j3_unavailable", self._summary, int(max_rows), as_of)
        return rows

    # -- internals ----------------------------------------------------------

    def _detail(
        self,
        db: Any,
        parsed: int,
        as_of: Optional[date] = None,
        include_summary: bool = False,
    ) -> dict:
        header_rows = db.execute_query(build_cartera_header_sql(), (parsed,))
        if not isinstance(header_rows, list) or not header_rows:
            raise ErpUnavailableError("customer_not_found")
        doc_rows = db.execute_query(build_cartera_docs_sql(), (parsed,))
        docs = (
            [dict(r) for r in doc_rows if isinstance(r, dict)]
            if isinstance(doc_rows, list)
            else []
        )
        credit_sales: dict = {}
        credit_notes: list = []
        credit_notes_available = True
        if include_summary:
            reference = (as_of or _business_today()).isoformat()
            params = (parsed, reference, reference)
            try:
                sales_rows = _run_aux_query(
                    db, build_cartera_credit_sales_sql(), params
                )
                if (
                    isinstance(sales_rows, list)
                    and sales_rows
                    and isinstance(sales_rows[0], dict)
                ):
                    credit_sales = dict(sales_rows[0])
            except Exception as exc:  # noqa: BLE001 — never hide AR invoices
                logger.warning(
                    "J3 cartera credit-sales query failed for terceros_id=%s: %s",
                    parsed,
                    exc,
                )
                credit_sales = {}
            try:
                note_rows = _run_aux_query(
                    db, build_cartera_credit_balances_sql(), (parsed,)
                )
                if isinstance(note_rows, list):
                    credit_notes = [dict(r) for r in note_rows if isinstance(r, dict)]
                else:
                    logger.warning(
                        "J3 cartera credit-balance query returned unexpected result for terceros_id=%s",
                        parsed,
                    )
                    credit_notes_available = False
            except Exception as exc:  # noqa: BLE001 — never hide AR invoices
                logger.warning(
                    "J3 cartera credit-balance query failed for terceros_id=%s: %s",
                    parsed,
                    exc,
                )
                credit_notes = []
                credit_notes_available = False
        return {
            "header": dict(header_rows[0]),
            "documents": docs,
            "credit_sales": credit_sales,
            "credit_notes": credit_notes,
            "credit_notes_available": credit_notes_available,
        }

    def _summary(self, db: Any, max_rows: int, as_of: Optional[date] = None) -> list:
        reference = (as_of or _business_today()).isoformat()
        rows = db.execute_query(build_cartera_summary_sql(int(max_rows)), (reference,))
        if not isinstance(rows, list):
            raise ErpUnavailableError("j3_unavailable")
        return [dict(r) for r in rows if isinstance(r, dict)]

    def _run(self, unknown_reason: str, fn: Callable[..., Any], *args: Any) -> Any:
        mode = (os.getenv("B2B_ERP_MODE") or "").strip().lower()
        if mode != "j3":
            raise ErpUnavailableError("b2b_erp_disabled")
        try:
            if self._db_factory is not None:
                return fn(self._db_factory(), *args)
            from business_analyzer.core.database import Database

            with Database(suppress_error_details=True) as db:
                return fn(db, *args)
        except (ErpUnavailableError, ErpTimeoutError):
            raise
        except Exception as exc:  # noqa: BLE001 — unknown J3 failure fails closed
            text = str(exc).lower()
            if any(marker in text for marker in _TIMEOUT_MARKERS):
                raise ErpTimeoutError("j3_timeout") from exc
            raise ErpUnavailableError(unknown_reason) from exc


def get_b2b_cartera_client() -> J3CarteraClient:
    """Single supported entry point for tool handlers."""
    return J3CarteraClient()


# ---------------------------------------------------------------------------
# Response shaping (whitelist, never passthrough)
# ---------------------------------------------------------------------------


def _as_decimal(value: Any) -> Optional[Decimal]:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, float):
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return parsed if parsed.is_finite() else None


def _money(value: Any) -> str:
    decimals = _as_decimal(value)
    out: str = format_amount(decimals) if decimals is not None else "0"
    return out


def _iso_date(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return ""


def _text(value: Any) -> str:
    return " ".join(str(value or "").split()) if value is not None else ""


def _bucket_days(due: Any, as_of: date) -> str:
    """Which aging bucket a document's due date lands in."""
    due_date = due if isinstance(due, date) and not isinstance(due, datetime) else None
    if isinstance(due, datetime):
        due_date = due.date()
    if due_date is None:
        return UNKNOWN_DUE_BUCKET
    days = (as_of - due_date).days
    if days <= 0:
        return "corriente"
    if days <= 30:
        return "vencido_30"
    if days <= 60:
        return "vencido_60"
    if days <= 90:
        return "vencido_90"
    if days <= 120:
        return "vencido_120"
    if days <= 360:
        return "vencido_360"
    return "vencido_superior"


def _empty_buckets() -> dict:
    return {key: "0.00" for key in BUCKET_KEYS}


def _as_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _fixed2(value: Optional[Decimal]) -> Optional[str]:
    if value is None:
        return None
    return str(format_amount(value.quantize(Decimal("0.01"))))


def _pct(part: Decimal, whole: Decimal) -> str:
    if whole == 0:
        return "0.00"
    return _fixed2(part * Decimal("100") / whole) or "0.00"


def _unavailable(reason: str) -> dict:
    return {
        "status": "unavailable",
        "reason": reason,
        "currency": None,
        "as_of": None,
        "terceros_id": None,
        "company_name": None,
        "cupo_total": None,
        "open_total": None,
        "buckets": None,
        "documents": [],
    }


UNAVAILABLE_KEYS = {
    "status",
    "reason",
    "currency",
    "as_of",
    "terceros_id",
    "company_name",
    "cupo_total",
    "open_total",
    "buckets",
    "documents",
}


def _fail(exc: Exception) -> dict:
    if isinstance(exc, ErpTimeoutError):
        return _unavailable("erp_timeout")
    return _unavailable(str(exc) or "erp_unavailable")


def cartera_detail_response(
    terceros_id: Any,
    erp: Any,
    *,
    now: Optional[datetime | date] = None,
    include_summary: bool = False,
) -> dict:
    """One company's open AR. ``now`` is injectable for deterministic aging.

    ``include_summary`` is opt-in so the B2B storefront keeps its original
    non-credit display shape. Only the admin BI tool requests the enriched
    summary and credit-sales query.
    """
    if isinstance(now, datetime):
        as_of = now.date()
    elif isinstance(now, date):
        as_of = now
    else:
        as_of = _business_today()
    parsed = parse_terceros_id(terceros_id)
    if parsed is None:
        return _unavailable("terceros_id_invalid")
    try:
        raw = erp.cartera_detail(parsed, now=as_of, include_summary=include_summary)
    except ErpUnavailableError as exc:
        return _fail(exc)
    except ErpTimeoutError as exc:
        return _fail(exc)
    except Exception:  # noqa: BLE001 — unknown boundary failure fails closed
        return _unavailable("erp_unavailable")

    header = dict(raw.get("header") or {})
    doc_rows = list(raw.get("documents") or [])
    buckets = _empty_buckets()
    if include_summary:
        buckets[UNKNOWN_DUE_BUCKET] = "0.00"
    open_total = Decimal("0")
    total_facturado = Decimal("0")
    total_abonos = Decimal("0")
    overdue_total = Decimal("0")
    current_total = Decimal("0")
    overdue_count = 0
    current_count = 0
    weighted_credit_days = Decimal("0")
    weighted_credit_base = Decimal("0")
    weighted_overdue_days = Decimal("0")
    weighted_overdue_base = Decimal("0")
    max_overdue_days = 0
    unknown_due_count = 0
    unknown_due_total = Decimal("0")
    documents = []
    for row in doc_rows:
        saldo = _as_decimal(row.get("saldo"))
        if saldo is None or saldo <= 0:
            continue
        open_total += saldo
        bucket = _bucket_days(row.get("fecha_vence"), as_of)
        if bucket == UNKNOWN_DUE_BUCKET and not include_summary:
            bucket = "corriente"
        if bucket == UNKNOWN_DUE_BUCKET:
            unknown_due_count += 1
            unknown_due_total += saldo
        bucket_base = _as_decimal(buckets[bucket]) or Decimal("0")
        buckets[bucket] = format_amount(bucket_base + saldo)
        document: dict[str, Any] = {
            "documentos_codigo": _text(row.get("documentos_codigo")),
            "numero_factura": _text(row.get("numero_factura")),
            "fecha": _iso_date(row.get("fecha")),
            "fecha_vence": _iso_date(row.get("fecha_vence")),
            "valor": _money(row.get("valor")),
            "saldo": _money(row.get("saldo")),
        }
        if include_summary:
            valor = _as_decimal(row.get("valor"))
            if valor is None:
                valor = saldo
            total_facturado += valor
            abono = valor - saldo
            if abono > 0:
                total_abonos += abono
            fecha = _as_date(row.get("fecha"))
            vence = _as_date(row.get("fecha_vence"))
            term_days = (vence - fecha).days if fecha and vence else None
            is_unknown_due = bucket == UNKNOWN_DUE_BUCKET
            overdue_days = max((as_of - vence).days, 0) if vence else None
            is_overdue = vence is not None and as_of > vence
            if is_overdue:
                overdue_count += 1
                overdue_total += saldo
                weighted_overdue_days += Decimal(overdue_days or 0) * saldo
                weighted_overdue_base += saldo
                max_overdue_days = max(max_overdue_days, overdue_days or 0)
            elif not is_unknown_due:
                current_count += 1
                current_total += saldo
            if term_days is not None:
                weighted_credit_days += Decimal(max(term_days, 0)) * saldo
                weighted_credit_base += saldo
            document.update(
                {
                    "dias_credito": term_days,
                    "dias_vencido": overdue_days,
                    "estado": (
                        "vencida"
                        if is_overdue
                        else ("sin_vencimiento" if is_unknown_due else "corriente")
                    ),
                    "bucket": bucket,
                }
            )
        documents.append(document)

    cupo_total = _money(header.get("cupo"))
    result = {
        "status": "ok",
        "reason": None,
        "currency": "COP",
        "as_of": as_of.isoformat(),
        "terceros_id": str(parsed),
        "company_name": _text(header.get("nombres")),
        "identificacion": _text(header.get("identificacion")),
        "ciudad": _text(header.get("ciudad")),
        "cupo_total": cupo_total,
        "open_total": format_amount(open_total),
        "buckets": buckets,
        "document_count": len(documents),
        "documents": documents,
    }
    if not include_summary:
        return result

    credit_notes_available = raw.get("credit_notes_available", True) is not False
    credit_notes = []
    credit_notes_total = Decimal("0")
    if credit_notes_available:
        for row in raw.get("credit_notes") or []:
            if not isinstance(row, dict):
                continue
            saldo = _as_decimal(row.get("saldo"))
            if saldo is None or saldo >= 0:
                continue
            credit_notes_total += saldo
            credit_notes.append(
                {
                    "documentos_codigo": _text(row.get("documentos_codigo")),
                    "numero_factura": _text(row.get("numero_factura")),
                    "fecha": _iso_date(row.get("fecha")),
                    "fecha_vence": _iso_date(row.get("fecha_vence")),
                    "valor": _money(row.get("valor")),
                    "saldo": _money(row.get("saldo")),
                }
            )
    net_total: Optional[Decimal] = (
        open_total + credit_notes_total if credit_notes_available else None
    )

    cupo_dec = _as_decimal(header.get("cupo")) or Decimal("0")
    cupo_disponible: Optional[str] = None
    cupo_estado: Optional[str] = None
    exceso_cupo: Optional[str] = None
    utilizacion_cupo: Optional[str] = None
    if cupo_dec > 0:
        if net_total is None:
            cupo_estado = "no_disponible"
        else:
            cupo_estado = "sobre_cupo" if net_total > cupo_dec else "dentro_cupo"
            cupo_disponible = _money(max(cupo_dec - net_total, Decimal("0")))
            exceso_cupo = _money(max(net_total - cupo_dec, Decimal("0")))
            utilizacion_cupo = _pct(max(net_total, Decimal("0")), cupo_dec)
    else:
        cupo_estado = "sin_cupo"

    credit_sales_row = dict(raw.get("credit_sales") or {})
    credit_sales = _as_decimal(credit_sales_row.get("credit_sales_365"))
    rotation: Optional[Decimal] = None
    rotation_days: Optional[Decimal] = None
    if credit_sales is not None and net_total is not None and net_total > 0:
        rotation = credit_sales / net_total
        if rotation > 0:
            rotation_days = Decimal("365") / rotation
    summary = {
        "document_count": len(documents),
        "overdue_document_count": overdue_count,
        "current_document_count": current_count,
        "total_facturado": format_amount(total_facturado),
        "abonos": format_amount(total_abonos),
        "open_total": format_amount(open_total),
        "notas_credito_estado": (
            "disponible" if credit_notes_available else "no_disponible"
        ),
        "notas_credito_count": len(credit_notes) if credit_notes_available else None,
        "notas_credito_total": (
            (_fixed2(credit_notes_total) or "0.00") if credit_notes_available else None
        ),
        "saldo_neto": _fixed2(net_total) if net_total is not None else None,
        "sin_vencimiento_count": unknown_due_count,
        "sin_vencimiento_total": format_amount(unknown_due_total),
        "overdue_total": format_amount(overdue_total),
        "current_total": format_amount(current_total),
        "overdue_pct": _pct(overdue_total, open_total),
        "cupo_total": cupo_total,
        "cupo_disponible": cupo_disponible,
        "cupo_estado": cupo_estado,
        "exceso_cupo": exceso_cupo,
        "utilizacion_cupo_pct": utilizacion_cupo,
        "dias_credito_promedio": (
            _fixed2(weighted_credit_days / weighted_credit_base)
            if weighted_credit_base > 0
            else None
        ),
        "dias_mora_promedio": (
            _fixed2(weighted_overdue_days / weighted_overdue_base)
            if weighted_overdue_base > 0
            else None
        ),
        "dias_mora_max": max_overdue_days,
        "dias_rotacion_credito": _fixed2(rotation_days),
        "rotacion_credito": _fixed2(rotation),
        "ventas_credito_365": (
            _money(credit_sales_row.get("credit_sales_365"))
            if credit_sales is not None
            else None
        ),
        "ventas_totales_365": (
            _money(credit_sales_row.get("total_sales_365"))
            if _as_decimal(credit_sales_row.get("total_sales_365")) is not None
            else None
        ),
        "facturas_credito_365": (
            int(credit_sales_row.get("credit_invoice_count_365") or 0)
            if credit_sales is not None
            else None
        ),
        "periodo_rotacion_dias": 365,
        "metodologia_rotacion": (
            "Rotación = ventas a crédito brutas con IVA (sin descontar "
            "devoluciones) de los últimos 365 días / cartera neta abierta "
            "actual; días de rotación = 365 / rotación."
        ),
    }
    result["notas_credito_estado"] = (
        "disponible" if credit_notes_available else "no_disponible"
    )
    result["saldo_neto"] = _fixed2(net_total) if net_total is not None else None
    result["credit_notes"] = credit_notes
    result["summary"] = summary
    return result


def cartera_summary_response(
    max_rows: Any,
    erp: Any,
    *,
    now: Optional[datetime | date] = None,
) -> dict:
    """All open accounts, biggest debt first, for the platform-admin view."""
    cap = _parse_max_rows(max_rows)
    if cap is None:
        return _unavailable("invalid_max_rows")
    if isinstance(now, datetime):
        as_of = now.date()
    elif isinstance(now, date):
        as_of = now
    else:
        as_of = _business_today()
    try:
        rows = erp.cartera_summary(cap, now=as_of)
    except ErpUnavailableError as exc:
        return _fail(exc)
    except ErpTimeoutError as exc:
        return _fail(exc)
    except Exception:  # noqa: BLE001 — unknown boundary failure fails closed
        return _unavailable("erp_unavailable")

    clients = []
    for row in rows:
        buckets = _empty_buckets()
        for key in BUCKET_KEYS:
            buckets[key] = _money(row.get(key))
        unknown_due_total = row.get(UNKNOWN_DUE_BUCKET)
        buckets[UNKNOWN_DUE_BUCKET] = _money(
            unknown_due_total if unknown_due_total is not None else Decimal("0.00")
        )
        overdue_total = sum(
            (
                dec
                for dec in (_as_decimal(buckets[key]) for key in BUCKET_KEYS[1:])
                if dec is not None
            ),
            Decimal("0"),
        )
        clients.append(
            {
                "terceros_id": _text(row.get("terceros_id")),
                "identificacion": _text(row.get("identificacion")),
                "nombres": _text(row.get("nombres")),
                "ciudad": _text(row.get("ciudad")),
                "cupo_total": _money(row.get("cupo")),
                "open_total": _money(row.get("open_total")),
                "buckets": buckets,
                "overdue_total": _fixed2(overdue_total) or "0.00",
                "documents": int(row.get("documents") or 0),
                "sin_vencimiento_count": int(row.get("sin_vencimiento_count") or 0),
                "sin_vencimiento_total": buckets[UNKNOWN_DUE_BUCKET],
            }
        )
    return {
        "status": "ok",
        "reason": None,
        "currency": "COP",
        "as_of": as_of.isoformat(),
        "open_total": format_amount(
            sum(
                (
                    dec
                    for dec in (_as_decimal(c["open_total"]) for c in clients)
                    if dec is not None
                ),
                Decimal("0"),
            )
        ),
        "client_count": len(clients),
        "clients": clients,
    }


def _parse_max_rows(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        if value is None:
            return SUMMARY_MAX_ROWS_DEFAULT
        return None
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
    elif isinstance(value, int):
        parsed = value
    else:
        return None
    if not 1 <= parsed <= SUMMARY_MAX_ROWS_CAP:
        return None
    return parsed
