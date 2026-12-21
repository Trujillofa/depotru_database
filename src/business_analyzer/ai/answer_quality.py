"""Spanish BI answer envelope. Never invents figures or echoes raw exceptions."""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from business_analyzer.ai.formatting import format_currency
from business_analyzer.core.row_limits import truncation_warning

BUSINESS_TIMEZONE = "America/Bogota"

_MONTHS = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}

_BRANCHES = (
    ("sika center", "FEF", "Sika Center"),
    ("sika", "FEF", "Sika Center"),
    ("calle 5", "FET", "Calle 5"),
    ("almacén principal", "FED", "Almacén Principal"),
    ("almacen principal", "FED", "Almacén Principal"),
)

_PUBLIC = {
    "empty": "La consulta no devolvió filas para ese filtro.",
    "zero": "El resultado es cero para ese filtro.",
    "missing": "Faltan datos para responder con la definición canónica.",
    "unsupported": "Esa pregunta no está soportada con los datos disponibles.",
    "ambiguous": "La pregunta es ambigua. Indique el periodo, la sucursal o la métrica.",
    "database": "No se pudo consultar la base de datos. Inténtelo de nuevo.",
    "ai": "No se pudo generar la consulta en este momento. Inténtelo de nuevo.",
    "auth": "No tiene autorización para esta consulta.",
    "invalid_sql": (
        "Solo se permiten consultas de lectura (SELECT/WITH). "
        "La SQL generada fue rechazada."
    ),
    "timeout": "La consulta superó el tiempo límite.",
}

_MONEY_HINTS = (
    "valor",
    "total",
    "siniva",
    "masiva",
    "utilidad",
    "costo",
    "iva",
    "ticket",
    "precio",
)


def public_message(kind: str) -> str:
    return _PUBLIC.get(kind, _PUBLIC["ai"])


def classify_exception(exc: BaseException) -> str:
    """Map an exception to a public failure kind. The message is not reused."""
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return "timeout"
    if "generationunavailable" in name or "circuit" in name:
        return "ai"
    if any(token in name for token in ("permission", "auth", "forbidden")):
        return "auth"
    if any(
        token in name for token in ("database", "operational", "interface", "query")
    ):
        return "database"
    return "ai"


def extract_period(question: str) -> dict[str, Any] | None:
    text = (question or "").lower()
    year_match = re.search(r"\b(20\d{2})\b", text)
    year = int(year_match.group(1)) if year_match else None
    month = next((num for name, num in _MONTHS.items() if name in text), None)
    if year and month:
        end_month = 1 if month == 12 else month + 1
        end_year = year + 1 if month == 12 else year
        return {
            "label": f"{month:02d}/{year}",
            "start": f"{year:04d}-{month:02d}-01",
            "end_exclusive": f"{end_year:04d}-{end_month:02d}-01",
            "timezone": BUSINESS_TIMEZONE,
        }
    if year and re.search(r"\baño\b|\bano\b", text):
        return {
            "label": str(year),
            "start": f"{year:04d}-01-01",
            "end_exclusive": f"{year + 1:04d}-01-01",
            "timezone": BUSINESS_TIMEZONE,
        }
    return None


def extract_branch(question: str) -> dict[str, str] | None:
    text = (question or "").lower()
    for needle, code, label in _BRANCHES:
        if needle in text:
            return {"code": code, "label": label}
    for code, label in (
        ("FED", "Almacén Principal"),
        ("FEF", "Sika Center"),
        ("FET", "Calle 5"),
    ):
        if re.search(rf"\b{code}\b", question or "", flags=re.IGNORECASE):
            return {"code": code, "label": label}
    return None


def vat_basis(question: str) -> str:
    text = (question or "").lower()
    if "sin iva" in text or "siniva" in text:
        return "sin_iva"
    if "con iva" in text or "más iva" in text or "mas iva" in text:
        return "con_iva"
    if re.search(r"\biva\b", text) and "utilidad" not in text and "margen" not in text:
        return "iva"
    if re.search(r"\b(?:ventas?|facturaci[oó]n|ticket|vendimos|vendieron)\b", text):
        return "con_iva"
    return "no_indicado"


def _plan_for_question(question: str):
    try:
        from business_analyzer.ai.deterministic_sql import build_query_plan

        return build_query_plan(question)
    except Exception:  # noqa: BLE001
        return None


_BRANCH_LABELS = {
    "FED": "Almacén Principal",
    "FEF": "Sika Center",
    "FET": "Calle 5",
}


def _period_presentation(plan) -> dict[str, Any] | None:
    if plan is None or not plan.periods:
        return None
    if len(plan.periods) == 1:
        period = plan.periods[0]
        return {
            "label": period.label,
            "start": period.start,
            "end_exclusive": period.end,
            "timezone": BUSINESS_TIMEZONE,
            "partial": period.partial,
        }
    return {
        "label": " vs ".join(period.label for period in plan.periods),
        "periods": [
            {
                "label": period.label,
                "start": period.start,
                "end_exclusive": period.end,
                "timezone": BUSINESS_TIMEZONE,
                "partial": period.partial,
            }
            for period in plan.periods
        ],
        "timezone": BUSINESS_TIMEZONE,
    }


def _branch_presentation(plan) -> dict[str, Any] | None:
    if plan is None:
        return None
    branch = plan.branch_filter
    if branch is not None:
        label = _BRANCH_LABELS.get(branch.value, branch.value)
        if branch.negative:
            label = f"Sin {label}"
        return {
            "code": branch.value,
            "label": label,
            "negative": branch.negative,
        }
    for item in plan.filters:
        if item.kind == "branch_in":
            codes = item.value.split(",")
            return {
                "code": ",".join(codes),
                "label": ", ".join(_BRANCH_LABELS.get(code, code) for code in codes),
            }
    if plan.branch_comparison:
        codes = plan.branch_comparison
        return {
            "code": ",".join(codes),
            "label": ", ".join(_BRANCH_LABELS.get(code, code) for code in codes),
        }
    return None


_GROUPING_LABELS = {
    "branch": "sucursal",
    "brand": "marca",
    "supplier": "proveedor",
    "vendor": "vendedor",
    "product": "producto",
    "category": "categoría",
    "customer": "cliente",
    "day": "día",
    "month": "mes",
    "weekday": "día de la semana",
    "credit_cash": "crédito/contado",
    "document_type": "tipo de documento",
}

_METRIC_LABELS = {
    "sales": "ventas",
    "cost": "costo",
    "profit": "utilidad bruta",
    "tax": "IVA",
    "quantity": "cantidad",
    "quantity_negative": "cantidad negativa",
    "margin": "margen bruto",
    "ticket": "ticket promedio",
    "returns": "devoluciones",
    "count_documents": "documentos",
    "count_invoices": "facturas",
    "count_sales": "ventas (conteo)",
    "customers": "clientes distintos",
    "vendors_distinct": "vendedores distintos",
    "brands_distinct": "marcas distintas",
    "categories_distinct": "categorías distintas",
    "subcategories_distinct": "subcategorías distintas",
    "special": "consulta especial",
}

_VAT_LABELS = {
    "sin_iva": "sin IVA",
    "con_iva": "con IVA",
    "iva": "IVA",
    "no_indicado": "sin base de IVA indicada",
}


def _comparison_presentation(plan) -> dict[str, Any] | None:
    if plan is None or not plan.comparison:
        return None
    if plan.comparison == "period":
        labels = [period.label for period in plan.periods]
    elif plan.comparison == "branches" and plan.branch_comparison:
        labels = [_BRANCH_LABELS.get(code, code) for code in plan.branch_comparison]
    else:
        labels = []
    return {"kind": plan.comparison, "labels": labels}


def _applied_filters(plan) -> list[dict[str, Any]]:
    if plan is None:
        return []
    result: list[dict[str, Any]] = []
    for item in plan.filters:
        if item.kind == "sql":
            result.append({"kind": "sql", "expression": item.value})
            continue
        if item.kind in {"branch", "branch_in"}:
            values = [
                _BRANCH_LABELS.get(code, code)
                for code in (
                    item.value.split(",") if item.kind == "branch_in" else [item.value]
                )
            ]
            result.append(
                {
                    "kind": item.kind,
                    "value": ", ".join(values),
                    "negative": bool(item.negative),
                }
            )
            continue
        result.append(
            {
                "kind": item.kind,
                "value": item.value,
                "negative": bool(item.negative),
            }
        )
    return result


def _question_has_period(question: str) -> bool:
    if not question:
        return False
    try:
        from business_analyzer.ai.deterministic_sql import question_has_closed_period

        return bool(question_has_closed_period(question))
    except Exception:  # noqa: BLE001
        return extract_period(question) is not None


def _limitations(plan, kind: str | None, question: str = "") -> list[str]:
    notes = [
        "Zona horaria de negocio: America/Bogota.",
        "Las ventas de banco_datos excluyen los documentos XY, AS, TS, YX e ISC.",
        "Las devoluciones (cantidad negativa) siguen en el neto salvo que la pregunta las excluya.",
    ]
    if plan is None or not plan.periods:
        if not _question_has_period(question):
            notes.append(
                "La pregunta no fija un periodo cerrado; no se asume un rango."
            )
    if plan is not None:
        if plan.metric in {"sales", "ticket"} and not plan.explicit_tax:
            notes.append(
                "Sin mención explícita de IVA, las ventas se reportan con IVA (TotalMasIva)."
            )
        for period in plan.periods:
            if period.partial:
                end_date = (
                    date.fromisoformat(period.end) - timedelta(days=1)
                ).isoformat()
                notes.append(f"Periodo en curso: datos hasta {end_date}.")
        if plan.grouping:
            label = _GROUPING_LABELS.get(plan.grouping, plan.grouping)
            notes.append(f"Agrupación: {label}.")
        if plan.rank_n is not None:
            notes.append(f"Límite de resultados: {plan.rank_n}.")
            metric = _METRIC_LABELS.get(plan.metric, plan.metric)
            vat = _VAT_LABELS.get(plan.vat_basis, plan.vat_basis)
            notes.append(f"Criterio: primeros {plan.rank_n} por {metric} ({vat}).")
            if plan.rank_default_size:
                notes.append(
                    f"Se muestran los primeros {plan.rank_n} resultados por defecto."
                )
    if kind in {"unsupported", "missing"}:
        notes.append(
            "No se inventó una fórmula ni una cifra para datos no disponibles."
        )
    return notes


def _moneyish(column: str) -> bool:
    compact = re.sub(r"[^a-z]", "", column.lower())
    return any(hint in compact for hint in _MONEY_HINTS)


def _decimal_or_none(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value))
    if isinstance(value, str):
        token = value.strip().replace("$", "").replace(" ", "")
        if not token or not re.fullmatch(r"-?\d+(?:[.,]\d+)?", token):
            return None
        return Decimal(token.replace(",", "."))
    return None


def summarize_rows(columns: list[Any], rows: list[Any]) -> tuple[str, str | None]:
    """Format values already present in rows. Does not aggregate beyond one cell."""
    if not rows:
        return public_message("empty"), "empty"
    if len(rows) == 1 and isinstance(rows[0], dict):
        numeric = []
        for key, value in rows[0].items():
            parsed = _decimal_or_none(value)
            if parsed is not None:
                numeric.append((str(key), parsed))
        if len(numeric) == 1:
            key, parsed = numeric[0]
            if parsed == 0:
                return public_message("zero"), "zero"
            if _moneyish(key):
                shown = format_currency(
                    float(parsed), 0 if parsed == parsed.to_integral() else 2
                )
                return f"{key}: {shown} COP", None
            return f"{key}: {parsed}", None
    count = len(rows)
    return f"La consulta devolvió {count} filas.", None


def present_answer(
    question: str, payload: dict[str, Any], plan: Any = None
) -> dict[str, Any]:
    """Attach a Spanish presentation built from the query plan, not prose."""
    out = dict(payload)
    kind = out.get("failure_kind")
    if not isinstance(kind, str):
        kind = None
    raw_rows = out.get("rows")
    raw_columns = out.get("columns")
    rows: list[Any] = raw_rows if isinstance(raw_rows, list) else []
    columns: list[Any] = raw_columns if isinstance(raw_columns, list) else []
    if out.get("type") == "error" or out.get("ok") is False:
        kind = kind or "ai"
        message = out.get("error") if isinstance(out.get("error"), str) else ""
        if not message or _looks_like_traceback(message):
            message = public_message(kind)
            out["error"] = message
        answer = message
    elif out.get("type") == "text" and isinstance(out.get("text"), str):
        answer = out["text"]
    else:
        answer, detected = summarize_rows(columns, rows)
        if detected and kind is None:
            kind = detected
            out["failure_kind"] = detected
    if kind:
        out["failure_kind"] = kind
    if plan is None and question:
        plan = _plan_for_question(question)
    truncated = bool(out.get("truncated"))
    response_limit = out.get("row_limit")
    if not isinstance(response_limit, int):
        response_limit = plan.rank_n if plan is not None else None
    limitations = _limitations(plan, kind, question)
    if truncated:
        limitations.append(truncation_warning())
    out["presentation"] = {
        "answer": answer,
        "period": _period_presentation(plan),
        "currency": "COP",
        "metric": plan.metric if plan is not None else None,
        "metric_label": (
            _METRIC_LABELS.get(plan.metric, plan.metric) if plan is not None else None
        ),
        "grouping": (
            {
                "key": plan.grouping,
                "label": _GROUPING_LABELS.get(plan.grouping, plan.grouping),
            }
            if plan is not None and plan.grouping
            else None
        ),
        "comparison": _comparison_presentation(plan),
        "vat_basis": plan.vat_basis if plan is not None else "no_indicado",
        "vat_basis_label": _VAT_LABELS.get(
            plan.vat_basis if plan is not None else "no_indicado",
            "no_indicado",
        ),
        "branch": _branch_presentation(plan),
        "row_limit": response_limit,
        "row_count": out.get("row_count"),
        "total_row_count": out.get("total_row_count"),
        "truncated": truncated,
        "filters": {
            "document_exclusions": ["XY", "AS", "TS", "YX", "ISC"],
            "timezone": BUSINESS_TIMEZONE,
            "applied": _applied_filters(plan),
        },
        "baseline": None,
        "interpretation": (
            None
            if kind
            in {"ai", "database", "auth", "invalid_sql", "timeout", "unsupported"}
            else "La cifra proviene de las filas ejecutadas, no de una estimación."
        ),
        "limitations": limitations,
    }
    return out


def _looks_like_traceback(message: str) -> bool:
    lowered = message.lower()
    return any(
        token in lowered
        for token in (
            "traceback",
            "exception",
            "pymssql",
            "api key",
            "bearer ",
            "password",
        )
    )
