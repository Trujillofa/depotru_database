"""Spanish BI answer envelope. Never invents figures or echoes raw exceptions."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from business_analyzer.ai.formatting import format_currency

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


def _limitations(question: str, kind: str | None) -> list[str]:
    notes = [
        "Zona horaria de negocio: America/Bogota.",
        "Las ventas de banco_datos excluyen los documentos XY, AS, TS, YX e ISC.",
        "Las devoluciones (cantidad negativa) siguen en el neto salvo que la pregunta las excluya.",
    ]
    if extract_period(question) is None:
        notes.append("La pregunta no fija un periodo cerrado; no se asume un rango.")
    lowered = (question or "").lower()
    if (
        vat_basis(question) == "con_iva"
        and "sin iva" not in lowered
        and "con iva" not in lowered
        and not re.search(r"\biva\b", lowered)
    ):
        notes.append(
            "Sin mención explícita de IVA, las ventas se reportan con IVA (TotalMasIva)."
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


def present_answer(question: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Attach a Spanish presentation. Keeps a caller-supplied public error string."""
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
    branch = extract_branch(question)
    period = extract_period(question)
    out["presentation"] = {
        "answer": answer,
        "period": period,
        "currency": "COP",
        "vat_basis": vat_basis(question),
        "branch": branch,
        "filters": {
            "document_exclusions": ["XY", "AS", "TS", "YX", "ISC"],
            "timezone": BUSINESS_TIMEZONE,
        },
        "baseline": None,
        "interpretation": (
            None
            if kind
            in {"ai", "database", "auth", "invalid_sql", "timeout", "unsupported"}
            else "La cifra proviene de las filas ejecutadas, no de una estimación."
        ),
        "limitations": _limitations(question, kind),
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
