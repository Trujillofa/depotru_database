"""Sales-facing BI ERP reads for DT Inbox (BI_INTERNAL scope).

Read-only helpers for last invoice price, open AR (J3 cartera alias),
recent sales documents, and single-document lookup. Parameterized SQL
only; fails closed on bad ids / ERP errors.
"""

from __future__ import annotations

import os
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping, Optional

from depotru_kernel.documents import excluded_document_sql_in_list
from depotru_tools.registry import ToolContext
from modules.b2b.cartera import cartera_detail_response, get_b2b_cartera_client
from modules.b2b.contracts import format_amount
from modules.b2b.j3_customer_quote import parse_terceros_id

_DOC_SPLIT = re.compile(r"^([A-Za-z]{2,4})\s*[-/\s]?\s*(\d+)$")
_DEFAULT_ORDERS_LIMIT = 20
_ORDERS_LIMIT_CAP = 50
_LAST_PRICE_LIMIT = 5


def _unavailable(reason: str, **extra: Any) -> dict:
    payload = {"status": "unavailable", "reason": reason, "ok": False}
    payload.update(extra)
    return payload


def _money(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        amount: str = format_amount(Decimal(str(value)))
        return amount
    except (InvalidOperation, ValueError, TypeError):
        return None


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _iso_date(value: Any) -> Optional[str]:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        try:
            stamped = value.isoformat()
            return str(stamped)[:10]
        except Exception:  # noqa: BLE001
            return None
    text = str(value).strip()
    return text[:10] if text else None


def _db_table() -> str:
    return (os.getenv("DB_TABLE") or "banco_datos").strip() or "banco_datos"


def _get_db() -> Any:
    from business_analyzer.core.db_factory import get_database

    return get_database(reuse=True)


def _parse_document(documento: Any) -> Optional[tuple[str, str]]:
    if documento is None:
        return None
    raw = str(documento).strip()
    if not raw:
        return None
    match = _DOC_SPLIT.match(raw)
    if not match:
        return None
    return match.group(1).upper(), match.group(2)


def _parse_limit(value: Any, *, default: int, cap: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    if parsed < 1:
        return default
    return min(parsed, cap)


# ---------------------------------------------------------------------------
# bi.customer_ar_summary — sales alias over J3 cartera detail
# ---------------------------------------------------------------------------


def customer_ar_summary(
    ctx: ToolContext,
    params: Mapping[str, Any],
    *,
    erp: Any = None,
) -> dict:
    """Open AR for one TercerosID (same shape as b2b.cartera_detail)."""
    del ctx  # audience already enforced by registry
    client = erp if erp is not None else get_b2b_cartera_client()
    raw = cartera_detail_response(params.get("terceros_id"), client)
    result: dict[str, Any] = dict(raw)
    result["ok"] = result.get("status") == "ok"
    return result


# ---------------------------------------------------------------------------
# bi.customer_last_price — last billed unit price from banco_datos
# ---------------------------------------------------------------------------


def _last_price_sql(*, has_sku: bool, has_name: bool) -> str:
    table = _db_table()
    excluded = excluded_document_sql_in_list()
    filters = [
        "bd.TercerosID = %s",
        f"bd.DocumentosCodigo NOT IN ({excluded})",
        "bd.Cantidad <> 0",
    ]
    if has_sku:
        filters.append("bd.ArticulosCodigo = %s")
    if has_name:
        filters.append("bd.ArticulosNombre LIKE %s")
    where = " AND ".join(filters)
    return f"""
SELECT TOP {_LAST_PRICE_LIMIT}
    bd.ArticulosCodigo AS sku,
    bd.ArticulosNombre AS name,
    bd.Fecha AS fecha,
    bd.DocumentosCodigo AS documentos_codigo,
    bd.NumeroDocumento AS numero_documento,
    CAST(bd.Cantidad AS DECIMAL(18, 4)) AS cantidad,
    CAST(bd.TotalSinIva AS DECIMAL(18, 2)) AS total_sin_iva,
    CAST(
        CASE
            WHEN bd.Cantidad = 0 THEN NULL
            ELSE bd.TotalSinIva / NULLIF(ABS(bd.Cantidad), 0)
        END AS DECIMAL(18, 4)
    ) AS unit_price_net
FROM {table} bd
WHERE {where}
ORDER BY bd.Fecha DESC, bd.VentaID DESC
""".strip()


def customer_last_price(
    ctx: ToolContext,
    params: Mapping[str, Any],
    *,
    db_factory: Optional[Callable[[], Any]] = None,
) -> dict:
    del ctx
    terceros_id = parse_terceros_id(params.get("terceros_id"))
    if terceros_id is None:
        return _unavailable("terceros_id_invalid")

    sku = _text(params.get("sku") or params.get("producto_codigo"))
    producto = _text(params.get("producto") or params.get("product"))
    # If producto looks like a pure SKU code, treat as sku.
    if sku is None and producto and producto.isalnum() and len(producto) <= 20:
        sku = producto
        producto = None

    has_sku = bool(sku)
    has_name = bool(producto) and not has_sku
    if not has_sku and not has_name:
        return _unavailable("producto_required")

    bind: list[Any] = [terceros_id]
    if has_sku:
        bind.append(sku)
    if has_name:
        bind.append(f"%{producto}%")

    try:
        db = db_factory() if db_factory is not None else _get_db()
        rows = db.execute_query(
            _last_price_sql(has_sku=has_sku, has_name=has_name), tuple(bind)
        )
    except Exception as exc:  # noqa: BLE001 — fail closed at ERP boundary
        return _unavailable("erp_unavailable", detail=str(exc)[:200])

    if not isinstance(rows, list) or not rows:
        return {
            "status": "ok",
            "ok": True,
            "terceros_id": str(terceros_id),
            "query": {"sku": sku, "producto": producto},
            "prices": [],
            "count": 0,
        }

    prices = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        doc_code = _text(row.get("documentos_codigo"))
        doc_num = _text(row.get("numero_documento"))
        documento = f"{doc_code}-{doc_num}" if doc_code and doc_num else None
        prices.append(
            {
                "sku": _text(row.get("sku")),
                "name": _text(row.get("name")),
                "fecha": _iso_date(row.get("fecha")),
                "documento": documento,
                "documentos_codigo": doc_code,
                "numero_documento": doc_num,
                "cantidad": _money(row.get("cantidad")),
                "total_sin_iva": _money(row.get("total_sin_iva")),
                "unit_price_net": _money(row.get("unit_price_net")),
                "currency": "COP",
            }
        )

    return {
        "status": "ok",
        "ok": True,
        "terceros_id": str(terceros_id),
        "query": {"sku": sku, "producto": producto},
        "prices": prices,
        "count": len(prices),
        "latest": prices[0] if prices else None,
    }


# ---------------------------------------------------------------------------
# bi.customer_orders — recent sales documents for a customer
# ---------------------------------------------------------------------------


def _orders_sql(limit: int, *, periodo_mode: Optional[str] = None) -> str:
    table = _db_table()
    excluded = excluded_document_sql_in_list()
    periodo_clause = ""
    if periodo_mode == "month":
        periodo_clause = "\n  AND bd.periodo = %s"
    elif periodo_mode == "year":
        periodo_clause = "\n  AND bd.ano = %s"
    return f"""
SELECT TOP {int(limit)}
    bd.DocumentosCodigo AS documentos_codigo,
    bd.NumeroDocumento AS numero_documento,
    MAX(bd.Fecha) AS fecha,
    MAX(bd.TercerosNombres) AS customer_name,
    COUNT(*) AS line_count,
    CAST(SUM(bd.TotalSinIva) AS DECIMAL(18, 2)) AS total_sin_iva,
    CAST(SUM(bd.TotalMasIva) AS DECIMAL(18, 2)) AS total_mas_iva,
    MAX(bd.vendedor_codigo) AS vendedor_codigo
FROM {table} bd
WHERE bd.TercerosID = %s
  AND bd.DocumentosCodigo NOT IN ({excluded}){periodo_clause}
GROUP BY bd.DocumentosCodigo, bd.NumeroDocumento
ORDER BY MAX(bd.Fecha) DESC, bd.DocumentosCodigo, bd.NumeroDocumento
""".strip()


def customer_orders(
    ctx: ToolContext,
    params: Mapping[str, Any],
    *,
    db_factory: Optional[Callable[[], Any]] = None,
) -> dict:
    del ctx
    terceros_id = parse_terceros_id(params.get("terceros_id"))
    if terceros_id is None:
        return _unavailable("terceros_id_invalid")

    limit = _parse_limit(
        params.get("limit") or params.get("max_rows"),
        default=_DEFAULT_ORDERS_LIMIT,
        cap=_ORDERS_LIMIT_CAP,
    )
    # Optional periodo filter is accepted but not required (YYYY-MM or YYYY).
    periodo = _text(params.get("periodo"))
    periodo_mode: Optional[str] = None
    bind: list[Any] = [terceros_id]
    if periodo:
        if re.fullmatch(r"\d{4}-\d{2}", periodo):
            periodo_mode = "month"
            bind.append(periodo)
        elif re.fullmatch(r"\d{4}", periodo):
            periodo_mode = "year"
            bind.append(int(periodo))

    sql = _orders_sql(limit, periodo_mode=periodo_mode)

    try:
        db = db_factory() if db_factory is not None else _get_db()
        rows = db.execute_query(sql, tuple(bind))
    except Exception as exc:  # noqa: BLE001
        return _unavailable("erp_unavailable", detail=str(exc)[:200])

    orders = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        doc_code = _text(row.get("documentos_codigo"))
        doc_num = _text(row.get("numero_documento"))
        orders.append(
            {
                "documento": f"{doc_code}-{doc_num}" if doc_code and doc_num else None,
                "documentos_codigo": doc_code,
                "numero_documento": doc_num,
                "fecha": _iso_date(row.get("fecha")),
                "customer_name": _text(row.get("customer_name")),
                "line_count": int(row.get("line_count") or 0),
                "total_sin_iva": _money(row.get("total_sin_iva")),
                "total_mas_iva": _money(row.get("total_mas_iva")),
                "vendedor_codigo": _text(row.get("vendedor_codigo")),
                "currency": "COP",
            }
        )

    return {
        "status": "ok",
        "ok": True,
        "terceros_id": str(terceros_id),
        "periodo": periodo,
        "orders": orders,
        "count": len(orders),
    }


# ---------------------------------------------------------------------------
# bi.order_lookup — one sales document lines
# ---------------------------------------------------------------------------


def _order_lines_sql() -> str:
    table = _db_table()
    excluded = excluded_document_sql_in_list()
    return f"""
SELECT
    bd.ArticulosCodigo AS sku,
    bd.ArticulosNombre AS name,
    CAST(bd.Cantidad AS DECIMAL(18, 4)) AS cantidad,
    CAST(bd.TotalSinIva AS DECIMAL(18, 2)) AS total_sin_iva,
    CAST(bd.TotalMasIva AS DECIMAL(18, 2)) AS total_mas_iva,
    bd.Fecha AS fecha,
    bd.AlmacenCodigo AS almacen_codigo,
    bd.vendedor_codigo AS vendedor_codigo,
    bd.TercerosNombres AS customer_name,
    bd.DocumentosCodigo AS documentos_codigo,
    bd.NumeroDocumento AS numero_documento
FROM {table} bd
WHERE bd.TercerosID = %s
  AND bd.DocumentosCodigo = %s
  AND CAST(bd.NumeroDocumento AS VARCHAR(32)) = %s
  AND bd.DocumentosCodigo NOT IN ({excluded})
ORDER BY bd.ArticulosCodigo
""".strip()


def order_lookup(
    ctx: ToolContext,
    params: Mapping[str, Any],
    *,
    db_factory: Optional[Callable[[], Any]] = None,
) -> dict:
    del ctx
    terceros_id = parse_terceros_id(params.get("terceros_id"))
    if terceros_id is None:
        return _unavailable("terceros_id_invalid")

    doc_code = _text(params.get("documentos_codigo") or params.get("document_code"))
    doc_num = _text(
        params.get("numero_documento")
        or params.get("document_number")
        or params.get("numero")
    )
    if not doc_code or not doc_num:
        parsed = _parse_document(params.get("documento"))
        if parsed is None:
            return _unavailable("documento_invalid")
        doc_code, doc_num = parsed

    doc_code = doc_code.upper()
    vendedor = _text(params.get("vendedor_codigo"))

    try:
        db = db_factory() if db_factory is not None else _get_db()
        rows = db.execute_query(
            _order_lines_sql(), (terceros_id, doc_code, str(doc_num))
        )
    except Exception as exc:  # noqa: BLE001
        return _unavailable("erp_unavailable", detail=str(exc)[:200])

    if not isinstance(rows, list) or not rows:
        return {
            "status": "ok",
            "ok": True,
            "found": False,
            "terceros_id": str(terceros_id),
            "documento": f"{doc_code}-{doc_num}",
            "lines": [],
            "count": 0,
        }

    lines = []
    customer_name = None
    fecha = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        if vendedor:
            row_vendor = _text(row.get("vendedor_codigo"))
            if row_vendor and row_vendor != vendedor:
                continue
        customer_name = customer_name or _text(row.get("customer_name"))
        fecha = fecha or _iso_date(row.get("fecha"))
        lines.append(
            {
                "sku": _text(row.get("sku")),
                "name": _text(row.get("name")),
                "cantidad": _money(row.get("cantidad")),
                "total_sin_iva": _money(row.get("total_sin_iva")),
                "total_mas_iva": _money(row.get("total_mas_iva")),
                "almacen_codigo": _text(row.get("almacen_codigo")),
                "vendedor_codigo": _text(row.get("vendedor_codigo")),
            }
        )

    total_net = Decimal("0")
    total_gross = Decimal("0")
    for line in lines:
        try:
            net = line.get("total_sin_iva")
            gross = line.get("total_mas_iva")
            if isinstance(net, str) and net:
                total_net += Decimal(net)
            if isinstance(gross, str) and gross:
                total_gross += Decimal(gross)
        except (InvalidOperation, TypeError):
            pass

    return {
        "status": "ok",
        "ok": True,
        "found": bool(lines),
        "terceros_id": str(terceros_id),
        "documento": f"{doc_code}-{doc_num}",
        "documentos_codigo": doc_code,
        "numero_documento": doc_num,
        "fecha": fecha,
        "customer_name": customer_name,
        "total_sin_iva": format_amount(total_net) if lines else None,
        "total_mas_iva": format_amount(total_gross) if lines else None,
        "currency": "COP",
        "lines": lines,
        "count": len(lines),
    }
