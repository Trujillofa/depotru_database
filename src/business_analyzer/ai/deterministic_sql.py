"""Strict read-only SQL for one proven intent.

A question that is not fully recognized returns None. Callers must refuse
instead of substituting a company-wide sales total.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from depotru_kernel.documents import (
    commercial_invoice_sql_in_list,
    excluded_document_sql_in_list,
)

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
    ("sika center", "FEF"),
    ("almacen principal", "FED"),
    ("calle 5", "FET"),
    ("fet", "FET"),
    ("fed", "FED"),
    ("fef", "FEF"),
)
_RANK_WORDS = {"uno": 1, "tres": 3, "cinco": 5, "diez": 10}
_BLOCK = (
    "cartera",
    "rotacion",
    "presupuesto",
    "flete",
    "transporte",
    "whatsapp",
    "borra",
    "eliminar",
    "inventario",
    "comision",
)
_ALLOWED = {
    "a",
    "al",
    "ano",
    "articulo",
    "bodega",
    "bruta",
    "bruto",
    "cada",
    "calle",
    "cantidad",
    "cantidades",
    "center",
    "cinco",
    "clientes",
    "compara",
    "comparacion",
    "comparar",
    "con",
    "contra",
    "cual",
    "cuales",
    "cuantas",
    "cuanto",
    "cuantos",
    "de",
    "del",
    "devolucion",
    "devoluciones",
    "diez",
    "distintos",
    "distintas",
    "documento",
    "documentos",
    "durante",
    "el",
    "en",
    "es",
    "factura",
    "facturas",
    "fue",
    "fueron",
    "ganancia",
    "hubo",
    "importe",
    "iva",
    "incluyendo",
    "la",
    "las",
    "los",
    "marca",
    "margen",
    "mayor",
    "medio",
    "menor",
    "mes",
    "negativa",
    "negativas",
    "neta",
    "netas",
    "numero",
    "o",
    "para",
    "peores",
    "por",
    "primeros",
    "principal",
    "producto",
    "productos",
    "promedio",
    "proveedor",
    "que",
    "ranking",
    "se",
    "sin",
    "solo",
    "solamente",
    "son",
    "ticket",
    "top",
    "total",
    "tres",
    "unico",
    "unicos",
    "un",
    "una",
    "utilidad",
    "valor",
    "venta",
    "ventas",
    "versus",
    "vs",
    "y",
    "almacen",
    "vendedor",
}
_CLARIFY = (
    "No puedo responder esa pregunta con un total de toda la empresa. "
    "Indique un mes, un año y un solo cálculo, con los filtros explícitos, "
    "o reformule la comparación."
)
_DOCS = (
    "COUNT(DISTINCT CASE WHEN NumeroDocumento IS NOT NULL "
    "THEN CONCAT(DocumentosCodigo, ':', NumeroDocumento) END)"
)


def clarification(question: str) -> str | None:
    """Spanish refusal when a business question is not a proven intent."""
    folded = _fold(question)
    if not folded or deterministic_sql(question) is not None:
        return None
    hints = (
        "venta",
        "factur",
        "margen",
        "utilidad",
        "ganancia",
        "ticket",
        "devoluc",
        "compara",
        "marca",
        "cliente",
        "producto",
        "sucursal",
        "bodega",
    )
    if any(hint in folded for hint in hints):
        return _CLARIFY
    return None


def deterministic_sql(question: str) -> str | None:
    """Return SQL only when every part of the question is recognized."""
    text = _fold(question)
    if not text or _blocked(text) or re.search(r"\bpor\b", text):
        return None
    if _unimplemented_qualifier(text):
        return None
    text, has_sin, has_con = _split_tax(text)
    if has_sin and has_con:
        return None
    parsed = _exclusions(text)
    if parsed is None:
        return None
    text, branch, branch_negative, filters, exclude_returns = parsed
    periods = _periods(text)
    if periods is None or any(
        not _month_is_closed(year, month) for year, month in periods
    ):
        return None
    comparison = _comparison(text)
    if comparison and len(periods) != 2:
        return None
    if not comparison and len(periods) != 1:
        return None
    metric = _metric(text, has_sin=has_sin, has_con=has_con)
    if metric is None or (exclude_returns and metric == "returns"):
        return None
    if "factur" in text and metric not in {"count_docs", "avg_sin", "avg_con"}:
        return None
    if comparison and metric not in {"sales_sin", "sales_con", "profit", "returns"}:
        return None
    rank_n = None
    ascending = bool(re.search(r"\b(menor|peores)\b", text))
    if metric == "ranking":
        if comparison:
            return None
        rank_n = _rank_n(text)
        if rank_n is None:
            return None
    extra = {str(year) for year, _month in periods}
    if rank_n is not None:
        extra.add(str(rank_n))
    if not _leftover_ok(text, extra):
        return None
    invoice_only = metric in {"count_docs", "avg_sin", "avg_con"}
    sql = _render(
        metric,
        periods,
        filters,
        branch,
        comparison,
        rank_n,
        ascending,
        branch_negative=branch_negative,
        exclude_returns=exclude_returns,
        invoice_only=invoice_only,
    )
    if sql is None or not _equivalent(
        metric,
        comparison,
        branch,
        filters,
        sql,
        branch_negative=branch_negative,
        exclude_returns=exclude_returns,
        invoice_only=invoice_only,
    ):
        return None
    return sql


def _fold(question: str) -> str:
    text = (question or "").lower()
    for src, dst in (
        ("á", "a"),
        ("é", "e"),
        ("í", "i"),
        ("ó", "o"),
        ("ú", "u"),
        ("ü", "u"),
        ("ñ", "n"),
    ):
        text = text.replace(src, dst)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def _unimplemented_qualifier(text: str) -> bool:
    """Refuse grouping, sign, and individual-document qualifiers."""
    if re.search(r"\b(cada|individual|individuales)\b", text):
        return True
    if re.search(r"\b(negativ[oa]s?|positiv[oa]s?)\b", text):
        return True
    return False


def _blocked(text: str) -> bool:
    if any(re.search(rf"\b{word}\b", text) for word in _BLOCK):
        return True
    if re.search(r"\b(excepto|salvo|excluyendo)\b", text):
        return True
    if "sin incluir" in text or "no incluir" in text or "que no " in text:
        return True
    if re.search(r"\b(distinto|diferente) de\b", text):
        return True
    if "sin iva" in text and "con iva" in text:
        return True
    return False


def _business_today() -> date:
    """Closed months follow the business clock, not the server's UTC date."""
    return datetime.now(ZoneInfo("America/Bogota")).date()


def _month_is_closed(year: int, month: int) -> bool:
    today = _business_today()
    return (year, month) < (today.year, today.month)


def _split_tax(text: str) -> tuple[str, bool, bool]:
    has_sin = "sin iva" in text
    has_con = "con iva" in text
    return _remove(_remove(text, "sin iva"), "con iva"), has_sin, has_con


def _exclusions(
    text: str,
) -> tuple[str, str | None, bool, list[str], bool] | None:
    """Pull explicit negations out of the question. Unknown ``sin`` refuses."""
    exclude_returns = bool(re.search(r"\bsin devoluciones?\b", text))
    if exclude_returns:
        text = _remove(_remove(text, "sin devoluciones"), "sin devolucion")
    branch: str | None = None
    negative = False
    for phrase, code in _BRANCHES:
        marker = f"sin {phrase}"
        if re.search(rf"\b{re.escape(marker)}\b", text):
            if branch is not None and branch != code:
                return None
            branch = code
            negative = True
            text = _remove(text, marker)
    filters: list[str] = []
    for keyword, column in (
        ("marca", "marca"),
        ("proveedor", "proveedor"),
        ("articulo", "ArticulosCodigo"),
        ("producto", "ArticulosCodigo"),
        ("bodega", "AlmacenCodigo"),
    ):
        match = re.search(rf"\bsin {keyword}\s+([a-z0-9]{{2,24}})\b", text)
        if match is None:
            continue
        token = match.group(1)
        if not _token_ok(token):
            return None
        filters.append(f"{column} <> '{token.upper()}'")
        text = _remove(text, match.group(0))
    if re.search(r"\bsin\b", text):
        return None
    if negative:
        rest, positive = _branch(text)
        if rest is None or positive is not None:
            return None
        text = rest
    else:
        rest, positive = _branch(text)
        if rest is None:
            return None
        text = rest
        branch = positive
    filtered, positive_filters = _filters(text)
    if filtered is None:
        return None
    filters.extend(positive_filters)
    seen: set[str] = set()
    for item in filters:
        column = item.split(" ", 1)[0]
        if column in seen:
            return None
        seen.add(column)
    return filtered, branch, negative, filters, exclude_returns


def _branch(text: str) -> tuple[str | None, str | None]:
    found: list[tuple[str, str]] = []
    for phrase, code in _BRANCHES:
        if re.search(rf"\b{re.escape(phrase)}\b", text):
            found.append((phrase, code))
    codes = {code for _phrase, code in found}
    if len(codes) > 1:
        return None, None
    if not found:
        if re.search(r"\b(sucursal|sede)\b", text):
            return None, None
        return text, None
    phrase, code = max(found, key=lambda item: len(item[0]))
    return _remove(text, phrase), code


def _filters(text: str) -> tuple[str | None, list[str]]:
    filters: list[str] = []
    customers = bool(
        re.search(
            r"\b(cuantos clientes|numero de clientes|clientes distintos|"
            r"clientes unicos)\b",
            text,
        )
    )
    if re.search(r"\bclientes?\b", text) and not customers:
        return None, []
    for keyword, column in (
        ("marca", "marca"),
        ("proveedor", "proveedor"),
        ("articulo", "ArticulosCodigo"),
        ("producto", "ArticulosCodigo"),
        ("bodega", "AlmacenCodigo"),
    ):
        if not re.search(rf"\b{keyword}\b", text):
            continue
        if len(re.findall(rf"\b{keyword}\b", text)) > 1:
            return None, []
        match = re.search(rf"\b{keyword}\s+([a-z0-9]{{2,24}})\b", text)
        if match is None or not _token_ok(match.group(1)):
            return None, []
        filters.append(f"{column} = '{match.group(1).upper()}'")
        text = _remove(text, match.group(0))
    if re.search(r"\bvendedor\b", text):
        match = re.search(r"\bvendedor\s+(\d{1,6})\b", text)
        if match is None:
            return None, []
        filters.append(f"vendedor_codigo = '{match.group(1)}'")
        text = _remove(text, match.group(0))
    return text, filters


def _token_ok(token: str) -> bool:
    if token in _MONTHS or token in _ALLOWED or token in _RANK_WORDS:
        return False
    if re.fullmatch(r"20\d{2}", token):
        return False
    return True


def _periods(text: str) -> list[tuple[int, int]] | None:
    months: list[int] = []
    years: list[int] = []
    for token in text.split():
        if token in _MONTHS:
            months.append(_MONTHS[token])
        elif re.fullmatch(r"20\d{2}", token):
            years.append(int(token))
    if not months or not years:
        return None
    if len(years) == 1:
        periods = [(years[0], month) for month in months]
    elif len(years) == len(months):
        periods = list(zip(years, months))
    else:
        return None
    if len(periods) > 2 or len(set(periods)) != len(periods):
        return None
    return periods


def _comparison(text: str) -> bool:
    return bool(re.search(r"\b(compara|comparar|comparacion|contra|versus|vs)\b", text))


def _metric(text: str, *, has_sin: bool, has_con: bool) -> str | None:
    kinds: list[str] = []
    if re.search(r"\b(cuantas|cuantos|numero|cantidad)\b", text) and "factur" in text:
        kinds.append("count_docs")
    if "ticket" in text and ("promedio" in text or "medio" in text):
        kinds.append("avg")
    elif "promedio" in text:
        return None
    if "margen" in text:
        kinds.append("margin")
    if "utilidad" in text or "ganancia" in text:
        kinds.append("profit")
    if "devoluc" in text:
        kinds.append("returns")
    if re.search(
        r"\b(cuantos clientes|numero de clientes|clientes distintos|"
        r"clientes unicos)\b",
        text,
    ):
        kinds.append("customers")
    if _ranking(text):
        kinds.append("ranking")
    if "venta" in text or re.search(r"\btotal\b", text):
        kinds.append("sales")
    if len(set(kinds)) > 1 and re.search(r"\by\b", text):
        return None
    resolved = _resolve_sales_and_returns(text, kinds)
    if resolved is None:
        return None
    kinds = resolved
    if "ranking" in kinds:
        kinds = [kind for kind in kinds if kind != "sales"]
    if "avg" in kinds or "margin" in kinds or "profit" in kinds or "returns" in kinds:
        kinds = [kind for kind in kinds if kind != "sales"]
    if "customers" in kinds:
        kinds = [kind for kind in kinds if kind != "sales"]
    if len(set(kinds)) != 1:
        return None
    kind = kinds[0]
    if kind == "count_docs":
        return "count_docs"
    if kind == "customers":
        return "customers"
    if kind == "ranking":
        if has_con or not has_sin:
            return None
        return "ranking"
    if kind in {"profit", "margin", "returns"}:
        if has_con or not has_sin:
            return None
        return kind
    if kind == "avg":
        if has_sin and not has_con:
            return "avg_sin"
        if has_con and not has_sin:
            return "avg_con"
        return None
    if has_sin:
        return "sales_sin"
    if has_con:
        return "sales_con"
    return None


def _include_returns(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:con|incluyendo)(?:\s+(?:las|los))?\s+devoluciones?\b",
            text,
        )
    )


def _returns_object(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:de|del)(?:\s+(?:las|los))?\s+devoluciones?\b",
            text,
        )
        or re.search(
            r"\bdevoluciones?\s+de(?:\s+(?:las|los))?\s+ventas?\b",
            text,
        )
    )


def _only_returns(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:solo|solamente)(?:\s+de)?(?:\s+(?:las|los))?\s+" r"devoluciones?\b",
            text,
        )
    )


def _resolve_sales_and_returns(text: str, kinds: list[str]) -> list[str] | None:
    """Keep sales when returns are included. Refuse a competing pair."""
    if "returns" not in kinds or "sales" not in kinds:
        return kinds
    include = _include_returns(text)
    only = _only_returns(text)
    object_returns = _returns_object(text)
    has_sales_noun = "venta" in text
    if include and (only or object_returns):
        return None
    if include:
        if not has_sales_noun:
            return None
        return [kind for kind in kinds if kind != "returns"]
    if only and has_sales_noun:
        return None
    if object_returns or only:
        return [kind for kind in kinds if kind != "sales"]
    return None


def _ranking(text: str) -> bool:
    if re.search(r"\b(top|mejores|peores|ranking|primeros)\b", text):
        return True
    return bool(re.search(r"\b(mayor|menor)\b", text) and "producto" in text)


def _rank_n(text: str) -> int | None:
    numbers = [int(token) for token in re.findall(r"\b(\d{1,2})\b", text)]
    words = [_RANK_WORDS[token] for token in text.split() if token in _RANK_WORDS]
    chosen = numbers + words
    if len(set(chosen)) != 1:
        return None
    number = chosen[0]
    if 1 <= number <= 20:
        return number
    return None


def _leftover_ok(text: str, extra: set[str]) -> bool:
    if re.search(r"\bo\b", text):
        return False
    allowed = _ALLOWED | set(_MONTHS) | extra
    return all(token in allowed for token in text.split())


def _remove(text: str, phrase: str) -> str:
    return " ".join(re.sub(rf"\b{re.escape(phrase)}\b", " ", text).split())


def _equivalent(
    metric: str,
    comparison: bool,
    branch: str | None,
    filters: list[str],
    sql: str,
    *,
    branch_negative: bool,
    exclude_returns: bool,
    invoice_only: bool,
) -> bool:
    """Reject a company-wide sum that dropped a requested dimension."""
    folded = sql.lower()
    if "documentoscodigo not in" not in folded:
        return False
    if invoice_only and "documentoscodigo in ('fed', 'fef', 'fet')" not in folded:
        return False
    if invoice_only and "numerodocumento is not null" not in folded:
        return False
    if metric == "count_docs" and "sum(totalsiniva)" in folded:
        return False
    if (
        metric in {"profit", "margin", "returns", "sales_sin"}
        and "totalmasiva" in folded
    ):
        return False
    if comparison and ("valor_a" not in folded or "valor_b" not in folded):
        return False
    if not comparison and metric != "ranking" and " as valor" not in folded:
        return False
    if branch:
        operator = "<>" if branch_negative else "="
        if f"documentoscodigo {operator} '{branch.lower()}'" not in folded:
            return False
    if exclude_returns and "cantidad >= 0" not in folded:
        return False
    return all(item.lower() in folded for item in filters)


def _render(
    metric: str,
    periods: list[tuple[int, int]],
    filters: list[str],
    branch: str | None,
    comparison: bool,
    rank_n: int | None,
    ascending: bool,
    *,
    branch_negative: bool,
    exclude_returns: bool,
    invoice_only: bool,
) -> str | None:
    ranges = [_window(year, month) for year, month in periods]
    where = _where(
        ranges,
        filters,
        branch,
        branch_negative=branch_negative,
        exclude_returns=exclude_returns,
        invoice_only=invoice_only,
    )
    if comparison:
        column = _column(metric)
        if column is None:
            return None
        left, right = ranges
        return (
            "SELECT "
            f"{_period_sum(column, left, 'valor_a')}, "
            f"{_period_sum(column, right, 'valor_b')} "
            f"FROM banco_datos WHERE {where}"
        )
    if metric == "ranking":
        direction = "ASC" if ascending else "DESC"
        return (
            f"SELECT TOP {rank_n} ArticulosCodigo AS clave, "
            "CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {where} "
            "GROUP BY ArticulosCodigo "
            f"ORDER BY valor {direction}, clave ASC"
        )
    value = _value(metric)
    if value is None:
        return None
    return f"SELECT {value} AS valor FROM banco_datos WHERE {where}"


def _column(metric: str) -> str | None:
    if metric == "sales_con":
        return "TotalMasIva"
    if metric == "profit":
        return "(TotalSinIva - ValorCosto)"
    if metric == "returns":
        return "CASE WHEN Cantidad < 0 THEN TotalSinIva ELSE 0 END"
    if metric == "sales_sin":
        return "TotalSinIva"
    return None


def _value(metric: str) -> str | None:
    if metric == "count_docs":
        return _DOCS
    if metric == "customers":
        return "COUNT(DISTINCT TercerosID)"
    if metric == "sales_sin":
        return "CAST(SUM(TotalSinIva) AS decimal(18, 2))"
    if metric == "sales_con":
        return "CAST(SUM(TotalMasIva) AS decimal(18, 2))"
    if metric == "profit":
        return "CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2))"
    if metric == "margin":
        return (
            "CAST(SUM(TotalSinIva - ValorCosto) / "
            "NULLIF(SUM(TotalSinIva), 0) AS decimal(18, 6))"
        )
    if metric == "returns":
        return (
            "CAST(SUM(CASE WHEN Cantidad < 0 THEN TotalSinIva ELSE 0 END) "
            "AS decimal(18, 2))"
        )
    if metric == "avg_sin":
        return f"CAST(SUM(TotalSinIva) / NULLIF({_DOCS}, 0) AS decimal(18, 2))"
    if metric == "avg_con":
        return f"CAST(SUM(TotalMasIva) / NULLIF({_DOCS}, 0) AS decimal(18, 2))"
    return None


def _period_sum(column: str, window: tuple[str, str], alias: str) -> str:
    start, end = window
    return (
        "CAST(SUM(CASE WHEN Fecha >= "
        f"'{start}' AND Fecha < '{end}' THEN {column} ELSE 0 END) "
        f"AS decimal(18, 2)) AS {alias}"
    )


def _window(year: int, month: int) -> tuple[str, str]:
    start = f"{year:04d}-{month:02d}-01"
    if month == 12:
        end = f"{year + 1:04d}-01-01"
    else:
        end = f"{year:04d}-{month + 1:02d}-01"
    return start, end


def _where(
    ranges: list[tuple[str, str]],
    filters: list[str],
    branch: str | None,
    *,
    branch_negative: bool,
    exclude_returns: bool,
    invoice_only: bool = False,
) -> str:
    dates = [f"(Fecha >= '{start}' AND Fecha < '{end}')" for start, end in ranges]
    # The OR group must be one predicate. Without the outer parentheses,
    # AND binds only to the second period and the first period is unfiltered.
    parts = [f"({' OR '.join(dates)})"]
    if branch:
        operator = "<>" if branch_negative else "="
        parts.append(f"DocumentosCodigo {operator} '{branch}'")
    if invoice_only:
        parts.append(f"DocumentosCodigo IN ({commercial_invoice_sql_in_list()})")
        parts.append("NumeroDocumento IS NOT NULL")
    if exclude_returns:
        parts.append("Cantidad >= 0")
    parts.extend(filters)
    parts.append(f"DocumentosCodigo NOT IN ({excluded_document_sql_in_list()})")
    return " AND ".join(parts)
