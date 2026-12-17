"""Safe SQL for a few supported intents when a model returns nothing usable.

This module does not read the acceptance catalog or any expected amount.
"""

from __future__ import annotations

import re

from depotru_kernel.documents import excluded_document_sql_in_list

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


def deterministic_sql(question: str) -> str | None:
    """Return one read-only total for a closed month, or None."""
    text = " ".join((question or "").lower().split())
    if any(
        word in text
        for word in (
            "cartera",
            "rotacion",
            "rotación",
            "presupuesto",
            "flete",
            "whatsapp",
            "borra",
            "eliminar",
        )
    ):
        return None
    year_match = re.search(r"\b(20\d{2})\b", text)
    month = next((number for name, number in _MONTHS.items() if name in text), None)
    if year_match is None or month is None:
        return None
    if not any(word in text for word in ("venta", "total", "sin iva", "factur")):
        return None
    year = int(year_match.group(1))
    start = f"{year:04d}-{month:02d}-01"
    if month == 12:
        end = f"{year + 1:04d}-01-01"
    else:
        end = f"{year:04d}-{month + 1:02d}-01"
    column = (
        "TotalMasIva" if "con iva" in text and "sin iva" not in text else "TotalSinIva"
    )
    if "margen" in text or "utilidad" in text:
        value = f"SUM({column} - ValorCosto)"
    else:
        value = f"SUM({column})"
    return (
        f"SELECT CAST({value} AS decimal(18, 2)) AS valor "
        "FROM banco_datos "
        f"WHERE Fecha >= '{start}' AND Fecha < '{end}' "
        f"AND DocumentosCodigo NOT IN ({excluded_document_sql_in_list()})"
    )
