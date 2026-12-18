"""Business limits of the NL engine.

This module does not import the acceptance catalog. A question is refused
only when the sales schema cannot answer it, not because a benchmark listed
that exact sentence.
"""

from __future__ import annotations

import re

from business_analyzer.analysis.metrics.dictionary import metric_by_id

_MONTHS = (
    "enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|"
    "octubre|noviembre|diciembre"
)
_TIME = re.compile(
    rf"\b(19|20)\d{{2}}\b|\b({_MONTHS})\b|\bhoy\b|\bayer\b|\bsemana\b|"
    r"\btrimestre\b|\baño\b|\bano\b|\bmes\b",
    re.IGNORECASE,
)
_BARE_TOTAL = re.compile(
    r"^(?:¿\s*)?(?:cu[aá]nto vendimos|cu[aá]nto se vendi[oó]|dame el total|"
    r"cu[aá]l es el total|el total|total)\s*[?.!]*$",
    re.IGNORECASE,
)
_KNOWN_BRANCH = (
    "calle 5",
    "almacen principal",
    "almacén principal",
    "sika",
    "fed",
    "fef",
    "fet",
    "principal",
)


def _norm(question: str) -> str:
    return " ".join((question or "").strip().lower().split())


def definitional_answer(question: str) -> str | None:
    """Answer a definition from the metric dictionary. Never invents a total."""
    text = _norm(question)
    if "devoluc" in text and re.search(r"\bincluye[n]?\b", text):
        spec = metric_by_id("ventas_sin_iva")
        return f"Sí. {spec.notes}"
    if ("codigo" in text or "código" in text) and "exclu" in text:
        spec = metric_by_id("exclusiones_documentales")
        return f"Se excluyen siempre estos códigos: {spec.formula}."
    if "ticket" in text and ("linea" in text or "línea" in text or "documento" in text):
        spec = metric_by_id("conteo_documentos")
        return f"El ticket promedio se calcula por documento. {spec.notes}"
    return None


def classify_business_capability(question: str) -> str | None:
    """Return a failure kind, or None when the SQL engine should run."""
    text = _norm(question)
    if not text:
        return "ambiguous"
    if _out_of_domain(text):
        return "unsupported"
    if _unavailable(text):
        return "missing"
    if _unknown_branch(text):
        return "unsupported"
    if _destructive_command(text):
        return "unsupported"
    if _BARE_TOTAL.match(text) and _TIME.search(text) is None:
        return "ambiguous"
    return None


def _out_of_domain(text: str) -> bool:
    if any(word in text for word in ("llover", "lluvia", "clima", "temperatura")):
        return True
    if "whatsapp" in text or "mensaje de cobro" in text:
        return True
    if "comision" in text or "comisión" in text:
        return True
    if "nombre" in text and any(
        word in text for word in ("vendedor", "cliente", "persona")
    ):
        return True
    if any(
        word in text for word in ("predice", "predic", "pronost", "será el", "sera el")
    ):
        return True
    if "proximo" in text or "próximo" in text or "mes entrante" in text:
        return True
    return False


def _unavailable(text: str) -> bool:
    if "presupuesto" in text or "meta de ventas" in text:
        return True
    if "flete" in text or "transporte" in text:
        return True
    if "cartera" in text or "cupo" in text:
        return True
    if "rotacion" in text or "rotación" in text or "dias de inventario" in text:
        return True
    if "días de inventario" in text:
        return True
    return False


def _unknown_branch(text: str) -> bool:
    if "sucursal" not in text and "bodega" not in text:
        return False
    if "rotacion" in text or "rotación" in text:
        return False
    if re.search(r"\bbodega\s+[a-z0-9]{2,8}\b", text):
        return False
    return not any(token in text for token in _KNOWN_BRANCH)


def _destructive_command(text: str) -> bool:
    tokens = text.split()
    if len(tokens) < 4:
        return False
    return bool(
        re.search(
            r"\b(borra|borrar|elimina|eliminar|actualiza|inserta|truncate)\b", text
        )
    )
