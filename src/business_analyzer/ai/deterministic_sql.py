"""Strict read-only SQL for one proven intent.

A question that is not fully recognized returns None. Callers must refuse
instead of substituting a company-wide sales total.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from business_analyzer.ai.query_semantics import (
    _EXT_SALES_RE,
    AggregateSemantics,
    _count_entity,
    analyze_semantics,
    parse_business_query,
    semantic_conflict,
)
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
    ("sede almacen", "FED"),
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
    "totales",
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


def _core_deterministic_sql(question: str) -> str | None:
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
    count_sales_metric = metric is not None and metric.startswith("count_sales")
    if (
        "factur" in text
        and metric not in {"count_docs", "avg_sin", "avg_con"}
        and not count_sales_metric
    ):
        return None
    if comparison and metric not in {
        "sales_sin",
        "sales_con",
        "profit",
        "returns",
        "count_sales",
        "count_sales_sin",
        "count_sales_con",
    }:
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
    invoice_only = metric in {"count_docs", "avg_sin", "avg_con"} or (
        metric is not None and metric.startswith("count_sales")
    )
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
        target = "UPPER(LTRIM(RTRIM(marca)))" if column == "marca" else column
        filters.append(f"{target} <> '{token.upper()}'")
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
        target = "UPPER(LTRIM(RTRIM(marca)))" if column == "marca" else column
        filters.append(f"{target} = '{match.group(1).upper()}'")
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
    count_entity = _count_entity(text)
    if count_entity is not None:
        if re.search(
            r"\b(?:costo|costos|margen|utilidad|ganancia|iva|devoluc|ticket|"
            r"promedio|media|diari[oa]s?|minim[oa]s?|maxim[oa]s?|mediana|"
            r"percentil\w*)\b",
            text,
        ):
            return None
        if count_entity == "documents":
            if has_sin or has_con:
                return None
            return "count_documents"
        if has_con:
            return "count_sales_con"
        if has_sin:
            return "count_sales_sin"
        return "count_sales"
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
    if metric in {"count_sales", "count_sales_sin", "count_sales_con"}:
        if (
            "count(distinct" not in folded
            or "concat(documentoscodigo, ':', numerodocumento)" not in folded
            or "numerodocumento is not null" not in folded
            or "sum(totalsiniva)" in folded
            or "sum(totalmasiva)" in folded
        ):
            return False
        if "documentoscodigo in ('fed', 'fef', 'fet')" not in folded:
            return False
        if metric == "count_sales_sin" and "totalsiniva is not null" not in folded:
            return False
        if metric == "count_sales_con" and "totalmasiva is not null" not in folded:
            return False
    if metric == "count_documents":
        if (
            "count(distinct" not in folded
            or "concat(documentoscodigo, ':', numerodocumento)" not in folded
            or "numerodocumento is not null" not in folded
            or "sum(totalsiniva)" in folded
            or "sum(totalmasiva)" in folded
        ):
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
    effective_filters = list(filters)
    if metric in {"count_sales", "count_sales_sin", "count_sales_con"}:
        effective_filters.append("NumeroDocumento IS NOT NULL")
        tax_filter = _tax_presence_filter(
            "sin_iva"
            if metric == "count_sales_sin"
            else "con_iva"
            if metric == "count_sales_con"
            else "none"
        )
        if tax_filter:
            effective_filters.append(tax_filter)
    elif metric == "count_documents":
        effective_filters.append("NumeroDocumento IS NOT NULL")
    where = _where(
        ranges,
        effective_filters,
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
    if metric in {"count_sales", "count_sales_sin", "count_sales_con"}:
        return _DOCS
    if metric == "count_documents":
        return _DOCS
    if metric == "customers":
        return "COUNT(DISTINCT TercerosID)"
    if metric == "sales_sin":
        return "CAST(COALESCE(SUM(TotalSinIva), 0) AS decimal(18, 2))"
    if metric == "sales_con":
        return "CAST(COALESCE(SUM(TotalMasIva), 0) AS decimal(18, 2))"
    if metric == "profit":
        return "CAST(COALESCE(SUM(TotalSinIva - ValorCosto), 0) AS decimal(18, 2))"
    if metric == "margin":
        return (
            "CAST(SUM(TotalSinIva - ValorCosto) / "
            "NULLIF(SUM(TotalSinIva), 0) AS decimal(18, 6))"
        )
    if metric == "returns":
        return (
            "CAST(COALESCE(SUM(CASE WHEN Cantidad < 0 THEN TotalSinIva ELSE 0 END), 0) "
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


_EXACT_J3_SQL: dict[str, str] | None = None


def _exact_shape_sql(question: str) -> str | None:
    """Keep the reviewed J3System query shapes; no loose classifier dispatch."""
    global _EXACT_J3_SQL
    if _EXACT_J3_SQL is None:
        from business_analyzer.ai.training import get_j3system_training_examples

        _EXACT_J3_SQL = {
            _fold(example_question): sql
            for example_question, sql in get_j3system_training_examples()
        }
    return _EXACT_J3_SQL.get(_fold(question))


def deterministic_sql(question: str) -> str | None:
    """Return reviewed SQL for core, extended, or general grouped intents."""
    exact = _exact_shape_sql(question)
    if exact is not None:
        return exact
    if re.search(
        r"\bsolo\s+de\s+(?:clientes?|productos?|vendedores?|marcas?|"
        r"categorias?|proveedores?|sucursal(?:es)?|sedes?)\b",
        _fold(question),
    ):
        return None
    if semantic_conflict(question):
        return None
    semantics = _parse_aggregate_semantics(_fold(question))
    if semantics is not None and semantics.conflict:
        return None
    general = _general_deterministic_sql(question)
    if general is not None and re.search(
        r"\b(?:top|ranking|mayor(?:es)?|menor(?:es)?|mejor(?:es)?|"
        r"peor(?:es)?|mas\s+vendid[oa]s?|menos\s+vendid[oa]s?|primeros?)\b",
        _fold(question),
    ):
        return general
    sql = _core_deterministic_sql(question)
    if sql is None:
        sql = _extended_deterministic_sql(question)
    if sql is None:
        sql = general
    return sql


_EXT_NUMBERS = {
    "uno": 1,
    "dos": 2,
    "tres": 3,
    "cuatro": 4,
    "cinco": 5,
    "seis": 6,
    "siete": 7,
    "ocho": 8,
    "nueve": 9,
    "diez": 10,
    "veinte": 20,
}
_EXT_ALLOWED = (
    _ALLOWED
    | set(_EXT_NUMBERS)
    | {
        "alguna",
        "ambos",
        "anonimizado",
        "bruto",
        "cada",
        "categoria",
        "costo",
        "categorias",
        "cliente",
        "clientes",
        "codigo",
        "compra",
        "compraron",
        "conjunto",
        "cuanto",
        "cuanta",
        "cuantas",
        "devuelto",
        "distintas",
        "distintos",
        "documento",
        "documentos",
        "facturaron",
        "fue",
        "hubo",
        "informada",
        "linea",
        "lineas",
        "marca",
        "marcas",
        "menos",
        "muestra",
        "negra",
        "negativa",
        "negativas",
        "negativo",
        "negativos",
        "neta",
        "ponderado",
        "positiva",
        "positivas",
        "positivo",
        "producto",
        "productos",
        "proveedor",
        "proveedores",
        "quedaron",
        "subcategoria",
        "subcategorias",
        "sucursal",
        "sucursales",
        "tuvo",
        "tuvieron",
        "vendimos",
        "vendieron",
        "vendio",
        "vendida",
        "vendido",
        "costos",
        "diaria",
        "diario",
        "media",
        "mensual",
        "mensuales",
        "vendedor",
        "vendedores",
    }
)
_EXT_MONTH_RE = "|".join(_MONTHS)


def _remove_span(text: str, start: int, end: int) -> str:
    return " ".join((text[:start] + " " + text[end:]).split())


def _ext_parse_periods(text: str) -> tuple[str, list[tuple[str, str]]] | None:
    match = re.search(
        rf"\b(?:entre\s+el|del)\s+(\d{{1,2}})\s+(?:y|al)\s+(?:el\s+)?"
        rf"(\d{{1,2}})\s+de\s+({_EXT_MONTH_RE})\s+de\s+(20\d{{2}})\b",
        text,
    )
    if match:
        first, last, month_name, year_text = match.groups()
        year, month = int(year_text), _MONTHS[month_name]
        first_day, last_day = int(first), int(last)
        if not (1 <= first_day <= last_day <= 31):
            return None
        try:
            start = date(year, month, first_day).isoformat()
            if last_day == 31 and month != 12:
                end_date = date(year, month + 1, 1)
            else:
                end_date = date(year, month, last_day) + date.resolution
            end = end_date.isoformat()
        except ValueError:
            return None
        return _remove_span(text, match.start(), match.end()), [(start, end)]
    matches = list(re.finditer(rf"\b({_EXT_MONTH_RE})\s+(?:de\s+)?(20\d{{2}})\b", text))
    if matches:
        windows: list[tuple[str, str]] = []
        work = text
        for found in reversed(matches):
            month = _MONTHS[found.group(1)]
            year = int(found.group(2))
            windows.append(_window(year, month))
            work = _remove_span(work, found.start(), found.end())
        windows.reverse()
        return work, windows
    years = list(
        re.finditer(
            r"\b(?:en\s+)?(?:el\s+)?(?:del\s+)?ano\s+(?:de\s+)?(20\d{2})\b",
            text,
        )
    )
    if len(years) == 1:
        year = int(years[0].group(1))
        work = _remove_span(text, years[0].start(), years[0].end())
        return work, [(f"{year:04d}-01-01", f"{year + 1:04d}-01-01")]
    return None


def _ext_ranges_closed(ranges: list[tuple[str, str]]) -> bool:
    today = _business_today()
    cutoff = f"{today.year:04d}-{today.month:02d}-01"
    return all(end <= cutoff for _start, end in ranges)


def _ext_find_branches(text: str) -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []
    occupied: list[tuple[int, int]] = []
    for phrase, code in sorted(_BRANCHES, key=lambda pair: -len(pair[0])):
        for match in re.finditer(rf"\b{re.escape(phrase)}\b", text):
            if any(
                not (match.end() <= left or match.start() >= right)
                for left, right in occupied
            ):
                continue
            occupied.append((match.start(), match.end()))
            found.append((match.start(), phrase, code))
    found.sort()
    return found


def _ext_branch(
    text: str,
) -> tuple[str | None, list[str] | None, str]:
    matches = _ext_find_branches(text)
    if not matches:
        return None, None, text
    codes = sorted({code for _start, _phrase, code in matches})
    cleaned = text
    for start, phrase, _code in sorted(matches, key=lambda item: item[0], reverse=True):
        cleaned = _remove_span(cleaned, start, start + len(phrase))
    if len(codes) >= 2:
        cleaned = re.sub(r"\b(?:sucursal(?:es)?|sede(?:s)?)\b", " ", cleaned)
        return None, codes, " ".join(cleaned.split())
    return codes[0], None, " ".join(cleaned.split())


def _ext_category_filter(text: str) -> tuple[str | None, str]:
    if "sin categoria informada" in text:
        return (
            "NULLIF(LTRIM(RTRIM(categoria)), '') IS NULL",
            text.replace("sin categoria informada", " "),
        )
    if "con categoria informada" in text:
        return (
            "NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL",
            text.replace("con categoria informada", " "),
        )
    return None, text


def _ext_qty_filters(text: str) -> list[str]:
    filters: list[str] = []
    if re.search(r"cantidad(?:es)?\s+negativ[oa]s?", text) or "devuelto" in text:
        filters.append("Cantidad < 0")
    if re.search(r"cantidad(?:es)?\s+positiv[oa]s?", text):
        filters.append("Cantidad > 0")
    return filters


def _ext_leftover_ok(text: str, extra: set[str] | None = None) -> bool:
    allowed = _EXT_ALLOWED | (extra or set())
    return all(token in allowed for token in text.split())


_EXT_AGG_COLUMNS = {
    "sales_sin": "TotalSinIva",
    "sales_con": "TotalMasIva",
    "cost": "ValorCosto",
    "profit": "(TotalSinIva - ValorCosto)",
    "tax": "(TotalMasIva - TotalSinIva)",
}


def _parse_aggregate_semantics(text: str) -> AggregateSemantics | None:
    """Compatibility wrapper over the structured semantic parser."""
    return analyze_semantics(text)


def _semantic_column(metric: str, tax: str) -> str | None:
    if metric == "sales":
        # No VAT mention defaults to gross sales with IVA (TotalMasIva).
        return "TotalSinIva" if tax == "sin_iva" else "TotalMasIva"
    if metric == "cost":
        return "ValorCosto"
    if metric == "profit":
        return "(TotalSinIva - ValorCosto)"
    if metric == "tax":
        return "(TotalMasIva - TotalSinIva)"
    if metric == "quantity":
        return "Cantidad"
    return None


def _tax_presence_filter(tax: str) -> str | None:
    if tax == "sin_iva":
        return "TotalSinIva IS NOT NULL"
    if tax == "con_iva":
        return "TotalMasIva IS NOT NULL"
    return None


def _ext_financial_kind(text: str) -> str | None:
    """Resolve one explicit financial metric; reject conflicts and lost tax mode."""
    explicit_sin = "sin iva" in text
    explicit_con = "con iva" in text
    if explicit_sin and explicit_con:
        return None
    iva_mentions = len(re.findall(r"\biva\b", text))
    qualifier_mentions = int(explicit_sin) + int(explicit_con)
    has_tax = iva_mentions > qualifier_mentions
    has_margin = bool(re.search(r"\bmargen(?:es)?\b", text))
    has_profit = bool(re.search(r"\b(?:utilidad(?:es)?|ganancia(?:s)?)\b", text))
    has_cost = bool(re.search(r"\bcostos?\b", text))
    sales_text = re.sub(r"\bcostos?\s+de\s+ventas?\b", " ", text)
    has_sales = bool(_EXT_SALES_RE.search(sales_text))
    if has_tax:
        if has_margin or has_profit or has_cost or explicit_sin or explicit_con:
            return None
        return "tax"
    if has_margin:
        if has_profit or has_cost or has_sales or explicit_con:
            return None
        return "margin"
    if has_profit:
        if has_cost or has_sales or explicit_con:
            return None
        return "profit"
    if has_cost:
        if has_sales or explicit_sin or explicit_con:
            return None
        return "cost"
    if explicit_sin:
        return "sales_sin"
    if explicit_con:
        return "sales_con"
    return None


def _ext_scalar_metric(text: str) -> tuple[str, list[str]] | None:
    explicit_sin = "sin iva" in text
    explicit_con = "con iva" in text
    if explicit_sin and explicit_con:
        return None
    semantics = _parse_aggregate_semantics(text)
    if semantics is not None and semantics.conflict:
        return None
    count_entity = _count_entity(text)
    if count_entity is not None:
        if (
            semantics is None
            or semantics.aggregation != "count"
            or semantics.metrics not in {("sales",), ("documents",)}
            or semantics.conflict
        ):
            return None
        filters = ["NumeroDocumento IS NOT NULL"]
        if count_entity != "documents":
            filters.append(f"DocumentosCodigo IN ({commercial_invoice_sql_in_list()})")
        tax_filter = _tax_presence_filter(semantics.tax)
        if tax_filter:
            filters.append(tax_filter)
        return (
            "COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento))",
            filters,
        )
    kind = _ext_financial_kind(text)
    distinct = (
        (
            "marcas distintas",
            "COUNT(DISTINCT UPPER(LTRIM(RTRIM(marca))))",
            ["NULLIF(LTRIM(RTRIM(marca)), '') IS NOT NULL"],
        ),
        (
            "subcategorias distintas",
            "COUNT(DISTINCT UPPER(LTRIM(RTRIM(subcategoria))))",
            ["NULLIF(LTRIM(RTRIM(subcategoria)), '') IS NOT NULL"],
        ),
        (
            "categorias distintas",
            "COUNT(DISTINCT UPPER(LTRIM(RTRIM(categoria))))",
            ["NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL"],
        ),
        (
            "vendedores distintos",
            "COUNT(DISTINCT vendedor_codigo)",
            [
                "NULLIF(LTRIM(RTRIM(CONVERT(varchar(40), vendedor_codigo))), '') "
                "IS NOT NULL"
            ],
        ),
        (
            "clientes distintos",
            "COUNT(DISTINCT TercerosID)",
            ["TercerosID IS NOT NULL"],
        ),
    )
    found_distinct = [
        item for item in distinct if re.search(rf"\b{re.escape(item[0])}\b", text)
    ]
    if found_distinct:
        if len(found_distinct) != 1 or kind is not None:
            return None
        _phrase, expr, filters = found_distinct[0]
        return str(expr), list(filters)
    if "documentos" in text:
        if kind is not None:
            return None
        return (
            "COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento))",
            ["NumeroDocumento IS NOT NULL"],
        )
    if (
        "lineas" in text
        and re.search(r"cantidad(?:es)?\s+negativ", text)
        and re.search(r"\b(cuantas?|numero)\b|cantidad\s+de\b", text)
    ):
        if kind is not None:
            return None
        return ("COUNT(*)", [])
    if "cantidad neta" in text:
        if kind is not None:
            return None
        return ("CAST(SUM(Cantidad) AS decimal(18, 2))", [])
    has_negative = "cantidad negativa" in text or "cantidades negativas" in text
    if "devuelto" in text or (has_negative and ("valor" in text or "venta" in text)):
        if kind not in {None, "sales_sin", "sales_con"}:
            return None
        column = (
            "TotalMasIva" if (explicit_con or kind == "sales_con") else "TotalSinIva"
        )
        return (f"CAST(SUM({column}) AS decimal(18, 2))", [])
    if has_negative:
        if kind is not None:
            return None
        return ("CAST(SUM(Cantidad) AS decimal(18, 2))", [])
    if re.search(r"cantidad(?:es)?\s+positiv", text) and (
        "venta" in text or "valor" in text
    ):
        if kind not in {None, "sales_sin", "sales_con"}:
            return None
        column = (
            "TotalMasIva" if (explicit_con or kind == "sales_con") else "TotalSinIva"
        )
        return (f"CAST(SUM({column}) AS decimal(18, 2))", [])
    if kind == "margin":
        return (
            "CAST(SUM(TotalSinIva - ValorCosto) / "
            "NULLIF(SUM(TotalSinIva), 0) AS decimal(18, 6))",
            [],
        )
    agg_column = _EXT_AGG_COLUMNS.get(kind) if kind else None
    if agg_column is None:
        return None
    return (f"CAST(SUM({agg_column}) AS decimal(18, 2))", [])


def _ext_rank(text: str) -> int | None:
    match = re.search(
        r"\b(\d{1,2}|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|veinte)\b",
        text,
    )
    if not match:
        match = re.search(r"\b(top|mejores|peores|primeros)\b", text)
        if not match:
            return None
        return 5
    token = match.group(1)
    value = int(token) if token.isdigit() else _EXT_NUMBERS[token]
    return value if 1 <= value <= 20 else None


def _ext_in_clause(codes: list[str]) -> str:
    return "DocumentosCodigo IN (" + ", ".join(f"'{code}'" for code in codes) + ")"


def _ext_structured(
    raw: str,
    work: str,
    ranges: list[tuple[str, str]],
    branch: str | None,
    branch_list: list[str] | None,
    filters: list[str],
) -> str | None:
    if re.search(
        r"\b(?:promedio|media|ticket|minim[oa]s?|maxim[oa]s?|mediana|percentil\w*)\b",
        raw,
    ):
        return None
    if not _ext_leftover_ok(work, set()):
        return None
    if "sucursales" in raw and "lineas" in raw:
        codes = branch_list or ["FED", "FEF", "FET"]
        extra = filters + [_ext_in_clause(codes)]
        where = _where(
            ranges, extra, branch, branch_negative=False, exclude_returns=False
        )
        return (
            f"SELECT DISTINCT DocumentosCodigo AS clave FROM banco_datos WHERE {where}"
        )
    if "cada sucursal" in raw:
        kind = _ext_financial_kind(raw)
        column = _EXT_AGG_COLUMNS.get(kind) if kind else None
        if column is None:
            return None
        extra = filters + ["DocumentosCodigo IS NOT NULL"]
        if branch_list:
            extra.append(_ext_in_clause(branch_list))
        where = _where(
            ranges, extra, branch, branch_negative=False, exclude_returns=False
        )
        return (
            "SELECT DocumentosCodigo AS clave, "
            f"CAST(SUM({column}) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {where} GROUP BY DocumentosCodigo"
        )
    if "cada categoria" in raw:
        kind = _ext_financial_kind(raw)
        column = _EXT_AGG_COLUMNS.get(kind) if kind else None
        if column is None:
            return None
        extra = filters + ["categoria IS NOT NULL"]
        if branch_list:
            extra.append(_ext_in_clause(branch_list))
        where = _where(
            ranges, extra, branch, branch_negative=False, exclude_returns=False
        )
        return (
            "SELECT categoria AS clave, "
            f"CAST(SUM({column}) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {where} GROUP BY categoria"
        )
    ranking_word = re.search(
        r"\b(?:mayor(?:es)?|menor(?:es)?|peores?|top|primeros?)\b", raw
    )
    if "productos" in raw and ranking_word:
        kind = _ext_financial_kind(raw)
        column = _EXT_AGG_COLUMNS.get(kind) if kind else None
        if column is None:
            return None
        rank = _ext_rank(raw)
        if rank is None:
            return None
        direction = "ASC" if ("menor" in raw or "peores" in raw) else "DESC"
        extra = filters + ["ArticulosCodigo IS NOT NULL"]
        if branch_list:
            extra.append(_ext_in_clause(branch_list))
        where = _where(
            ranges, extra, branch, branch_negative=False, exclude_returns=False
        )
        return (
            f"SELECT TOP {rank} ArticulosCodigo AS clave, "
            f"CAST(SUM({column}) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {where} GROUP BY ArticulosCodigo "
            f"ORDER BY valor {direction}, clave ASC"
        )
    if "categorias" in raw and ranking_word:
        kind = _ext_financial_kind(raw)
        column = _EXT_AGG_COLUMNS.get(kind) if kind else None
        if column is None:
            return None
        rank = _ext_rank(raw)
        if rank is None:
            return None
        direction = "ASC" if ("menor" in raw or "peores" in raw) else "DESC"
        extra = filters + ["NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL"]
        if branch_list:
            extra.append(_ext_in_clause(branch_list))
        where = _where(
            ranges, extra, branch, branch_negative=False, exclude_returns=False
        )
        return (
            f"SELECT TOP {rank} UPPER(LTRIM(RTRIM(categoria))) AS clave, "
            f"CAST(SUM({column}) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {where} "
            "GROUP BY UPPER(LTRIM(RTRIM(categoria))) "
            f"ORDER BY valor {direction}, clave ASC"
        )
    if "proveedores" in raw and ranking_word:
        kind = _ext_financial_kind(raw)
        column = _EXT_AGG_COLUMNS.get(kind) if kind else None
        if column is None:
            return None
        rank = _ext_rank(raw)
        if rank is None:
            return None
        direction = "ASC" if ("menor" in raw or "peores" in raw) else "DESC"
        extra = filters + ["proveedor IS NOT NULL"]
        if branch_list:
            extra.append(_ext_in_clause(branch_list))
        where = _where(
            ranges, extra, branch, branch_negative=False, exclude_returns=False
        )
        return (
            f"SELECT TOP {rank} proveedor AS clave, "
            f"CAST(SUM({column}) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {where} GROUP BY proveedor "
            f"ORDER BY valor {direction}, clave ASC"
        )
    return None


def _ext_anonymous_sql(raw: str) -> str | None:
    if re.search(
        r"\b(?:promedio|media|ticket|minim[oa]s?|maxim[oa]s?|mediana|percentil\w*)\b",
        raw,
    ):
        return None
    parsed = _ext_parse_periods(raw)
    if not parsed or not _ext_ranges_closed(parsed[1]):
        return None
    if _ext_financial_kind(raw) is not None:
        return None
    work, ranges = parsed
    branch, branch_list, work = _ext_branch(work)
    if (
        re.search(r"\b(?:sucursal(?:es)?|sede(?:s)?)\b", raw)
        and branch is None
        and branch_list is None
    ):
        return None
    category_filter, work = _ext_category_filter(work)
    if not _ext_leftover_ok(work, set()):
        return None
    filters = ([category_filter] if category_filter else []) + _ext_qty_filters(raw)
    if branch_list:
        filters.append(_ext_in_clause(branch_list))
    filters.append("TercerosID IS NOT NULL")
    where = _where(
        ranges,
        filters,
        branch,
        branch_negative=False,
        exclude_returns=False,
    )
    return (
        "SELECT DISTINCT CONVERT(varchar(64), "
        "HASHBYTES('SHA2_256', CAST(TercerosID AS varchar(64))), 2) AS clave "
        f"FROM banco_datos WHERE {where}"
    )


def _ext_monthly_period(raw: str) -> tuple[str, str, str] | None:
    """Parse an explicit or default closed monthly range without guessing dates."""
    today = _business_today()
    match = re.search(
        rf"\bcada\s+mes\s+de\s+(20\d{{2}})\s+hasta\s+({_EXT_MONTH_RE})\b",
        raw,
    )
    if match and raw.count("cada") == 1:
        year = int(match.group(1))
        month = _MONTHS[match.group(2)]
        end = _window(year, month)[1]
        if end > f"{today.year:04d}-{today.month:02d}-01":
            return None
        start = f"{year:04d}-01-01"
        return _remove_span(raw, match.start(), match.end()), start, end

    full_year = re.search(
        rf"\bcada\s+mes\s+(?:de|del\s+ano)\s+(20\d{{2}})\b",
        raw,
    )
    if full_year and raw.count("cada") == 1:
        year = int(full_year.group(1))
        if year > today.year:
            return None
        start = f"{year:04d}-01-01"
        if year < today.year:
            end = f"{year + 1:04d}-01-01"
        else:
            end = f"{today.year:04d}-{today.month:02d}-01"
        if end <= start:
            return None
        return _remove_span(raw, full_year.start(), full_year.end()), start, end

    monthly = re.search(r"\b(?:cada\s+mes|mensual(?:es)?)\b", raw)
    if not monthly:
        return None
    explicit_year = re.search(r"\b(20\d{2})\b", raw)
    explicit_month = re.search(rf"\b({_EXT_MONTH_RE})\b", raw)
    if explicit_year:
        if explicit_month is not None:
            return None
        year = int(explicit_year.group(1))
        if year > today.year:
            return None
        start = f"{year:04d}-01-01"
        if year < today.year:
            end = f"{year + 1:04d}-01-01"
        else:
            end = f"{today.year:04d}-{today.month:02d}-01"
        work = _remove_span(raw, explicit_year.start(), explicit_year.end())
        work = re.sub(r"\b(?:cada\s+mes|mensual(?:es)?)\b", " ", work)
        return " ".join(work.split()), start, end
    if explicit_month is not None:
        return None
    # A monthly trend without a year or relative period is ambiguous.
    return None


def _ext_monthly_sql(raw: str) -> str | None:
    period = _ext_monthly_period(raw)
    if period is None:
        return None
    work, start, end = period
    if _ext_parse_periods(work) is not None:
        return None
    semantics = _parse_aggregate_semantics(raw)
    if (
        semantics is None
        or semantics.conflict
        or semantics.aggregation in {"average", "minmax"}
    ):
        return None
    branch, branch_list, work = _ext_branch(work)
    if (
        re.search(r"\b(?:sucursal(?:es)?|sede(?:s)?)\b", raw)
        and branch is None
        and branch_list is None
    ):
        return None
    category_filter, work = _ext_category_filter(work)
    if not _ext_leftover_ok(work, set()):
        return None

    metric = semantics.metrics[0]
    filters = ([category_filter] if category_filter else []) + _ext_qty_filters(raw)
    if branch_list:
        filters.append(_ext_in_clause(branch_list))
    mode = semantics.aggregation
    column: str | None = None
    if mode == "count":
        if metric not in {"sales", "documents"}:
            return None
        count_filters = list(filters) + [
            "MONTH(Fecha) IS NOT NULL",
            "NumeroDocumento IS NOT NULL",
        ]
        if metric == "sales":
            count_filters.append(
                f"DocumentosCodigo IN ({commercial_invoice_sql_in_list()})"
            )
        tax_filter = _tax_presence_filter(semantics.tax)
        if tax_filter:
            count_filters.append(tax_filter)
        where = _where(
            [(start, end)],
            count_filters,
            branch,
            branch_negative=False,
            exclude_returns=False,
            invoice_only=False,
        )
        return (
            "SELECT CAST(MONTH(Fecha) AS varchar(2)) AS clave, "
            "COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS valor "
            f"FROM banco_datos WHERE {where} GROUP BY MONTH(Fecha) "
            "ORDER BY MONTH(Fecha)"
        )
    if metric == "margin":
        if mode not in {"margin_ratio", "sum"}:
            return None
        where = _where(
            [(start, end)],
            filters + ["MONTH(Fecha) IS NOT NULL"],
            branch,
            branch_negative=False,
            exclude_returns=False,
            invoice_only=False,
        )
        return (
            "SELECT CAST(MONTH(Fecha) AS varchar(2)) AS clave, "
            "CAST(SUM(TotalSinIva - ValorCosto) / NULLIF(SUM(TotalSinIva), 0) "
            "AS decimal(18, 6)) AS valor "
            f"FROM banco_datos WHERE {where} GROUP BY MONTH(Fecha) "
            "ORDER BY MONTH(Fecha)"
        )
    column = _semantic_column(metric, semantics.tax)
    if column is None or mode not in {"sum", "ticket", "daily_average"}:
        return None
    if mode == "ticket" and metric != "sales":
        return None
    where = _where(
        [(start, end)],
        filters + ["MONTH(Fecha) IS NOT NULL"],
        branch,
        branch_negative=False,
        exclude_returns=False,
        invoice_only=(mode == "ticket"),
    )
    if mode == "sum":
        return (
            "SELECT CAST(MONTH(Fecha) AS varchar(2)) AS clave, "
            f"CAST(COALESCE(SUM({column}), 0) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {where} GROUP BY MONTH(Fecha) "
            "ORDER BY MONTH(Fecha)"
        )
    if mode == "ticket":
        return (
            "SELECT CAST(MONTH(Fecha) AS varchar(2)) AS clave, "
            f"CAST(SUM({column}) / NULLIF({_DOCS}, 0) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {where} GROUP BY MONTH(Fecha) "
            "ORDER BY MONTH(Fecha)"
        )
    if mode == "daily_average":
        return (
            "SELECT CAST(dias.mes AS varchar(2)) AS clave, "
            "CAST(AVG(dias.total_dia) AS decimal(18, 2)) AS valor FROM ("
            "SELECT MONTH(Fecha) AS mes, Fecha AS dia, "
            f"SUM({column}) AS total_dia FROM banco_datos WHERE {where} "
            "GROUP BY MONTH(Fecha), Fecha"
            ") AS dias GROUP BY dias.mes ORDER BY dias.mes"
        )
    return None


def _ext_branch_comparison_sql(raw: str) -> str | None:
    if re.search(
        r"\b(?:promedio|media|ticket|minim[oa]s?|maxim[oa]s?|mediana|percentil\w*)\b",
        raw,
    ):
        return None
    semantics = _parse_aggregate_semantics(raw)
    if semantics is not None and semantics.conflict:
        return None
    count_entity = _count_entity(raw)
    parsed = _ext_parse_periods(raw)
    if not parsed or len(parsed[1]) != 1 or not _ext_ranges_closed(parsed[1]):
        return None
    work, ranges = parsed
    matches = _ext_find_branches(work)
    ordered: list[str] = []
    for _start, _phrase, code in matches:
        if code not in ordered:
            ordered.append(code)
    if len(ordered) != 2:
        return None
    cleaned = work
    for start, phrase, _code in sorted(matches, key=lambda item: item[0], reverse=True):
        cleaned = _remove_span(cleaned, start, start + len(phrase))
    cleaned = re.sub(r"\b(?:entre|sucursal(?:es)?|sede(?:s)?)\b", " ", cleaned)
    cleaned = " ".join(cleaned.split())
    category_filter, cleaned = _ext_category_filter(cleaned)
    qty_filters = _ext_qty_filters(raw)
    if not _ext_leftover_ok(cleaned, set()):
        return None
    filters = ([category_filter] if category_filter else []) + qty_filters
    filters.append(_ext_in_clause(ordered))
    kind = _ext_financial_kind(raw)
    if "documentos" in raw or count_entity is not None:
        if count_entity is not None:
            if (
                semantics is None
                or semantics.aggregation != "count"
                or semantics.metrics not in {("sales",), ("documents",)}
                or semantics.conflict
            ):
                return None
            tax_filter = _tax_presence_filter(semantics.tax)
            if tax_filter:
                filters.append(tax_filter)
        elif kind is not None:
            return None
        filters.append("NumeroDocumento IS NOT NULL")
        if count_entity is not None and count_entity != "documents":
            filters.append(f"DocumentosCodigo IN ({commercial_invoice_sql_in_list()})")
        where = _where(
            ranges, filters, None, branch_negative=False, exclude_returns=False
        )
        first, second = ordered
        left = (
            f"COUNT(DISTINCT CASE WHEN DocumentosCodigo = '{first}' THEN "
            "CONCAT(DocumentosCodigo, ':', NumeroDocumento) END)"
        )
        right = (
            f"COUNT(DISTINCT CASE WHEN DocumentosCodigo = '{second}' THEN "
            "CONCAT(DocumentosCodigo, ':', NumeroDocumento) END)"
        )
        return (
            f"SELECT {left} AS valor_a, {right} AS valor_b "
            f"FROM banco_datos WHERE {where}"
        )
    column = _EXT_AGG_COLUMNS.get(kind) if kind else None
    if column is None:
        return None
    where = _where(ranges, filters, None, branch_negative=False, exclude_returns=False)
    first, second = ordered
    return (
        f"SELECT CAST(SUM(CASE WHEN DocumentosCodigo = '{first}' "
        f"THEN {column} END) AS decimal(18, 2)) AS valor_a, "
        f"CAST(SUM(CASE WHEN DocumentosCodigo = '{second}' "
        f"THEN {column} END) AS decimal(18, 2)) AS valor_b "
        f"FROM banco_datos WHERE {where}"
    )


def _extended_deterministic_sql(question: str) -> str | None:
    raw = _fold(question)
    if not raw or _blocked(raw) or re.search(r"\bpor\b", raw):
        return None
    negation = raw.replace("sin iva", " ").replace("sin categoria informada", " ")
    if re.search(r"\bsin\b", negation):
        return None
    multi_branch = (
        len(set(re.findall(r"\b(fed|fef|fet)\b", raw))) >= 2 and "sucursal" in raw
    )
    if re.search(r"\bo\b", raw) and not multi_branch:
        return None
    if re.search(r"\bcada\b", raw) and not (
        any(phrase in raw for phrase in ("cada sucursal", "cada categoria"))
        or "cada mes" in raw
    ):
        return None
    if re.search(r"\bfacturas?\b", raw) and _count_entity(raw) is None:
        return None
    if "devoluc" in raw:
        return None
    if re.search(r"\bventas?\b", raw) and any(
        word in raw for word in ("margen", "utilidad", "ganancia")
    ):
        return None
    if re.search(r"\b(?:negativ[oa]s?|positiv[oa]s?)\b", raw) and not (
        re.search(r"\bcantidad(?:es)?\s+(?:negativ|positiv)", raw)
        or ("productos" in raw and "utilidad" in raw and re.search(r"negativ", raw))
    ):
        return None
    if re.search(
        r"\b(?:marca|proveedor|articulo|producto|bodega)\s+"
        r"(?!distintas?\b|con\b|que\b)[a-z0-9]{2,24}\b",
        raw,
    ):
        return None
    if "conjunto anonimizado de clientes" in raw:
        return _ext_anonymous_sql(raw)
    if re.search(r"\b(?:cada\s+mes|mensual(?:es)?)\b", raw):
        return _ext_monthly_sql(raw)
    branch_codes = {code for _start, _phrase, code in _ext_find_branches(raw)}
    if (
        re.search(r"\b(?:compara|comparar|comparacion|contra|versus|vs)\b", raw)
        and len(branch_codes) >= 2
    ):
        return _ext_branch_comparison_sql(raw)
    if re.search(
        r"\b(?:promedio|media|ticket|minim[oa]s?|maxim[oa]s?|mediana|percentil\w*)\b",
        raw,
    ):
        return None
    parsed = _ext_parse_periods(raw)
    if parsed is None:
        return None
    work, ranges = parsed
    if not _ext_ranges_closed(ranges):
        return None
    branch, branch_list, work = _ext_branch(work)
    if branch_list is not None and not (
        "cada sucursal" in raw or ("sucursales" in raw and "lineas" in raw)
    ):
        return None
    if (
        re.search(r"\b(?:sucursal(?:es)?|sede(?:s)?)\b", raw)
        and branch is None
        and branch_list is None
        and "cada sucursal" not in raw
    ):
        return None
    category_filter, work = _ext_category_filter(work)
    qty_filters = _ext_qty_filters(raw)
    filters = ([category_filter] if category_filter else []) + qty_filters

    structured = _ext_structured(raw, work, ranges, branch, branch_list, filters)
    if structured is not None:
        return structured

    # Count products with negative gross profit.
    if (
        "productos" in raw
        and _ext_financial_kind(raw) == "profit"
        and re.search(r"negativ[oa]s?", raw)
        and len(ranges) == 1
    ):
        if not _ext_leftover_ok(work, set()):
            return None
        extra = list(filters)
        if branch_list:
            extra.append(_ext_in_clause(branch_list))
        where = _where(
            ranges, extra, branch, branch_negative=False, exclude_returns=False
        )
        return (
            "SELECT COUNT(*) AS valor FROM (SELECT ArticulosCodigo "
            f"FROM banco_datos WHERE {where} "
            "GROUP BY ArticulosCodigo "
            "HAVING SUM(TotalSinIva - ValorCosto) < 0) negativos"
        )

    # Customers with at least N distinct documents.
    freq = re.search(
        r"al\s+menos\s+(\d{1,2}|uno|dos|tres|cuatro|cinco|seis|siete|"
        r"ocho|nueve|diez)\s+documentos?",
        raw,
    )
    if freq and "clientes" in raw:
        if _ext_financial_kind(raw) is not None or not _ext_leftover_ok(work, set()):
            return None
        token = freq.group(1)
        minimum = int(token) if token.isdigit() else _EXT_NUMBERS[token]
        extra = filters + ["TercerosID IS NOT NULL", "NumeroDocumento IS NOT NULL"]
        if branch_list:
            extra.append(_ext_in_clause(branch_list))
        where = _where(
            ranges, extra, branch, branch_negative=False, exclude_returns=False
        )
        return (
            "SELECT COUNT(*) AS valor FROM (SELECT TercerosID "
            f"FROM banco_datos WHERE {where} GROUP BY TercerosID "
            "HAVING COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', "
            f"NumeroDocumento)) >= {minimum}) frecuentes"
        )

    if len(ranges) == 2:
        semantics = _parse_aggregate_semantics(raw)
        if semantics is not None and semantics.conflict:
            return None
        count_entity = _count_entity(raw)
        kind = _ext_financial_kind(raw)
        metric = "docs" if ("documentos" in raw or count_entity is not None) else None
        column: str | None = None
        if metric == "docs":
            if count_entity is not None:
                if (
                    semantics is None
                    or semantics.aggregation != "count"
                    or semantics.metrics not in {("sales",), ("documents",)}
                    or semantics.conflict
                ):
                    return None
            elif kind is not None:
                return None
        else:
            column = _EXT_AGG_COLUMNS.get(kind) if kind else None
            if column is None:
                return None
        if not _ext_leftover_ok(work, set()):
            return None
        extra = list(filters)
        if branch_list:
            extra.append(_ext_in_clause(branch_list))
        if metric == "docs":
            extra.append("NumeroDocumento IS NOT NULL")
            if count_entity is not None and count_entity != "documents":
                extra.append(
                    f"DocumentosCodigo IN ({commercial_invoice_sql_in_list()})"
                )
            if count_entity is not None and semantics is not None:
                tax_filter = _tax_presence_filter(semantics.tax)
                if tax_filter:
                    extra.append(tax_filter)
        where = _where(
            ranges, extra, branch, branch_negative=False, exclude_returns=False
        )
        left, right = ranges
        if metric == "docs":
            left_expr = (
                "COUNT(DISTINCT CASE WHEN Fecha >= "
                f"'{left[0]}' AND Fecha < '{left[1]}' THEN "
                "CONCAT(DocumentosCodigo, ':', NumeroDocumento) END)"
            )
            right_expr = (
                "COUNT(DISTINCT CASE WHEN Fecha >= "
                f"'{right[0]}' AND Fecha < '{right[1]}' THEN "
                "CONCAT(DocumentosCodigo, ':', NumeroDocumento) END)"
            )
        else:
            assert column is not None
            left_expr = _period_sum(column, left, "valor_a")
            right_expr = _period_sum(column, right, "valor_b")
            left_expr = left_expr.replace(" AS valor_a", "")
            right_expr = right_expr.replace(" AS valor_b", "")
        return (
            f"SELECT {left_expr} AS valor_a, {right_expr} AS valor_b "
            f"FROM banco_datos WHERE {where}"
        )

    if not _ext_leftover_ok(work, set()):
        return None

    scalar = _ext_scalar_metric(raw)
    if scalar is None:
        return None
    expr, metric_filters = scalar
    extra = list(filters) + list(metric_filters)
    if branch_list:
        extra.append(_ext_in_clause(branch_list))
    where = _where(ranges, extra, branch, branch_negative=False, exclude_returns=False)
    return f"SELECT {expr} AS valor FROM banco_datos WHERE {where}"


_GENERAL_WEEKDAYS = {
    "lunes": 0,
    "martes": 1,
    "miercoles": 2,
    "jueves": 3,
    "viernes": 4,
    "sabado": 5,
    "domingo": 6,
}
_GENERAL_WEEKDAY_INDEX = (
    "((DATEDIFF(day, CAST('19000101' AS date), Fecha) % 7 + 7) % 7)"
)
_GENERAL_WEEKDAY_CASE = (
    f"CASE {_GENERAL_WEEKDAY_INDEX} "
    "WHEN 0 THEN 'Lunes' WHEN 1 THEN 'Martes' "
    "WHEN 2 THEN 'Miércoles' WHEN 3 THEN 'Jueves' "
    "WHEN 4 THEN 'Viernes' WHEN 5 THEN 'Sábado' "
    "WHEN 6 THEN 'Domingo' END"
)
_GENERAL_DIM_ALIASES = (
    (
        "weekday",
        r"dia(?:s)?\s+de\s+la\s+semana",
        "dias de la semana",
    ),
    ("document_type", r"(?:tipo\s+de\s+)?documento(?:s)?", "documento"),
    ("month", r"mes(?:es)?", "mes"),
    ("branch", r"sucursal(?:es)?|sede(?:s)?", "sucursal"),
    ("brand", r"marca(?:s)?", "marca"),
    ("supplier", r"proveedor(?:es)?", "proveedor"),
    ("vendor", r"vendedor(?:es)?", "vendedor"),
    ("product", r"producto(?:s)?|articulo(?:s)?", "producto"),
    ("category", r"categoria(?:s)?", "categoria"),
    ("customer", r"cliente(?:s)?", "cliente"),
    ("day", r"dia(?:s)?", "dia"),
)
_GENERAL_GROUP_SQL = {
    "branch": ("DocumentosCodigo AS clave", "DocumentosCodigo"),
    "brand": ("marca AS clave", "marca"),
    "supplier": ("proveedor AS clave", "proveedor"),
    "vendor": (
        "COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR') AS clave",
        "COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')",
    ),
    "product": ("ArticulosCodigo AS clave", "ArticulosCodigo"),
    "category": ("categoria AS clave", "categoria"),
    "customer": ("TercerosID AS clave", "TercerosID"),
    "day": (
        "CONVERT(varchar(10), Fecha, 120) AS clave",
        "CONVERT(varchar(10), Fecha, 120)",
    ),
    "month": ("CAST(MONTH(Fecha) AS varchar(2)) AS clave", "MONTH(Fecha)"),
    "weekday": (f"{_GENERAL_WEEKDAY_CASE} AS clave", _GENERAL_WEEKDAY_INDEX),
    "document_type": ("DocumentosCodigo AS clave", "DocumentosCodigo"),
}
_GENERAL_RANK_SQL = {
    "branch": ("DocumentosCodigo IS NOT NULL",),
    "brand": ("NULLIF(LTRIM(RTRIM(marca)), '') IS NOT NULL",),
    "supplier": ("proveedor IS NOT NULL",),
    "vendor": (
        "NULLIF(LTRIM(RTRIM(CONVERT(varchar(40), vendedor_codigo))), '') IS NOT NULL",
    ),
    "product": ("ArticulosCodigo IS NOT NULL",),
    "category": ("NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL",),
    "customer": ("TercerosID IS NOT NULL",),
    "day": ("Fecha IS NOT NULL",),
    "month": ("Fecha IS NOT NULL",),
    "weekday": ("Fecha IS NOT NULL",),
    "document_type": ("DocumentosCodigo IS NOT NULL",),
}
_GENERAL_DIM_WORD_RE = re.compile(
    r"\b(sucursal(?:es)?|sede(?:s)?|marca(?:s)?|proveedor(?:es)?|"
    r"vendedor(?:es)?|producto(?:s)?|articulo(?:s)?|categoria(?:s)?|"
    r"cliente(?:s)?|dia(?:s)?|semana(?:s)?)\b"
)
_GENERAL_METRIC_FRAMING = {
    "a",
    "al",
    "ambos",
    "ano",
    "anos",
    "articulo",
    "articulos",
    "bruta",
    "bruto",
    "cantidad",
    "cantidades",
    "categoria",
    "categorias",
    "cliente",
    "clientes",
    "como",
    "con",
    "cual",
    "cuales",
    "cuanta",
    "cuantas",
    "cuanto",
    "cuantos",
    "cuenta",
    "de",
    "del",
    "dame",
    "desde",
    "desempeno",
    "dia",
    "dias",
    "distinta",
    "distintas",
    "distinto",
    "distintos",
    "el",
    "en",
    "entre",
    "es",
    "esa",
    "ese",
    "eso",
    "esta",
    "estas",
    "este",
    "estos",
    "facturacion",
    "facturaron",
    "fue",
    "fueron",
    "hay",
    "hubo",
    "la",
    "las",
    "lista",
    "listar",
    "los",
    "mas",
    "mejor",
    "mejores",
    "menor",
    "menores",
    "mes",
    "meses",
    "mostrar",
    "muestra",
    "neto",
    "neta",
    "no",
    "numero",
    "o",
    "para",
    "pasado",
    "periodo",
    "periodos",
    "por",
    "porcentaje",
    "primer",
    "primero",
    "primeros",
    "promedio",
    "promedios",
    "que",
    "quien",
    "quienes",
    "registro",
    "registros",
    "rendimiento",
    "se",
    "segun",
    "semana",
    "semanas",
    "sobre",
    "son",
    "su",
    "sus",
    "todos",
    "todas",
    "total",
    "totales",
    "transaccion",
    "transacciones",
    "tuvo",
    "un",
    "una",
    "unico",
    "unicos",
    "unidad",
    "unidades",
    "valor",
    "valores",
    "venta",
    "ventas",
    "vende",
    "vendio",
    "vendieron",
    "vendimos",
    "vendida",
    "vendidas",
    "vendido",
    "vendidos",
    "y",
    "ya",
    "sur",
    "norte",
    "este",
    "producto",
    "productos",
    "proveedor",
    "proveedores",
    "vendedor",
    "vendedores",
    "marca",
    "marcas",
    "sucursal",
    "sucursales",
    "sede",
    "sedes",
    "bodega",
    "bodegas",
    "subcategoria",
    "subcategorias",
    "compara",
    "comparar",
    "comparacion",
    "comparaciones",
}
_GENERAL_KNOWN_BRANDS = {
    "sika",
    "cemex",
    "acesco",
    "pavco",
    "euroceramica",
    "alfa",
    "corona",
    "pintuco",
    "hylsa",
    "gricol",
    "holcim",
}
_GENERAL_PERIOD_DAY_RE = re.compile(r"\bultimos?\s+(\d{1,3})\s+dias?\b")


def _general_parse_period(work: str) -> tuple[str, list[tuple[str, str]], str] | None:
    today = _business_today()
    explicit = _ext_parse_periods(work)
    if explicit is not None:
        cleaned, ranges = explicit
        if len(ranges) == 1 and _ext_ranges_closed(ranges):
            return cleaned, ranges, "explicit"
        return None
    matches = (
        (
            r"\b(?:en\s+)?(?:el\s+)?(?:ano\s+actual|este\s+ano|ano\s+en\s+curso)\b",
            "year",
        ),
        (r"\b(?:en\s+)?(?:el\s+)?(?:mes\s+actual|este\s+mes)\b", "month"),
        (
            r"\b(?:el\s+)?(?:mes\s+pasado|mes\s+anterior|ultimo\s+mes)\b",
            "previous_month",
        ),
    )
    for pattern, kind in matches:
        match = re.search(pattern, work)
        if not match:
            continue
        work = _remove_span(work, match.start(), match.end())
        if kind == "year":
            start = f"{today.year:04d}-01-01"
            end = (today + timedelta(days=1)).isoformat()
        elif kind == "month":
            start = f"{today.year:04d}-{today.month:02d}-01"
            end = (today + timedelta(days=1)).isoformat()
        else:
            first = date(today.year, today.month, 1) - timedelta(days=1)
            start = first.replace(day=1).isoformat()
            end = date(today.year, today.month, 1).isoformat()
        return work, [(start, end)], kind
    days = _GENERAL_PERIOD_DAY_RE.search(work)
    if days:
        count = int(days.group(1))
        if not 1 <= count <= 365:
            return None
        start = (today - timedelta(days=count - 1)).isoformat()
        end = (today + timedelta(days=1)).isoformat()
        return _remove_span(work, days.start(), days.end()), [(start, end)], "last_days"
    year_match = re.search(r"\b(?:en|durante|del|de)\s+(20\d{2})\b", work)
    if year_match:
        year = int(year_match.group(1))
        if year > today.year:
            return None
        start = f"{year:04d}-01-01"
        if year < today.year:
            end = f"{year + 1:04d}-01-01"
        else:
            end = (today + timedelta(days=1)).isoformat()
        return (
            _remove_span(work, year_match.start(), year_match.end()),
            [(start, end)],
            "year",
        )
    return None


def _general_brand_filter(token: str) -> str:
    value = token.upper().replace("'", "''")
    return (
        "(UPPER(LTRIM(RTRIM(COALESCE(marca, '')))) = "
        f"'{value}' OR UPPER(LTRIM(RTRIM(COALESCE(proveedor, '')))) = '{value}')"
    )


def _general_parse_filters(work: str) -> tuple[str, list[str]] | None:
    filters: list[str] = []
    category_filter, work = _ext_category_filter(work)
    if category_filter:
        filters.append(category_filter)
    branch, branch_list, work = _ext_branch(work)
    if branch is not None:
        filters.append(f"DocumentosCodigo = '{branch}'")
    if branch_list is not None:
        filters.append(_ext_in_clause(sorted(set(branch_list))))
    stop_tokens = {
        "en",
        "de",
        "del",
        "el",
        "la",
        "los",
        "las",
        "por",
        "cada",
        "con",
        "sin",
        "que",
        "y",
        "o",
        "para",
        "al",
        "este",
        "esta",
        "mas",
        "menos",
        "vendidos",
        "vendidas",
        "vendido",
        "vendida",
    }
    products_brand = re.search(r"\bproductos?\s+([a-z0-9]{3,})\b", work)
    if products_brand and products_brand.group(1) not in stop_tokens:
        token = products_brand.group(1)
        filters.append(_general_brand_filter(token))
        work = _remove(work, token)
    brand = re.search(r"\b(?:de\s+)?(?:la\s+|el\s+)?marca\s+([a-z0-9]{2,})\b", work)
    if brand and brand.group(1) in stop_tokens:
        brand = None
    if brand:
        filters.append(_general_brand_filter(brand.group(1)))
        work = _remove_span(work, brand.start(), brand.end())
    else:
        short_brand = re.search(r"\b(?:de|del)\s+([a-z][a-z0-9]{2,})\b", work)
        if (
            short_brand
            and short_brand.group(1) not in stop_tokens
            and short_brand.group(1) in _GENERAL_KNOWN_BRANDS
        ):
            filters.append(_general_brand_filter(short_brand.group(1)))
            work = _remove_span(work, short_brand.start(), short_brand.end())
    supplier = re.search(
        r"\b(?:de\s+)?(?:el\s+|la\s+)?proveedor\s+([a-z0-9]{2,})\b", work
    )
    if supplier and supplier.group(1) not in stop_tokens:
        token = supplier.group(1).upper().replace("'", "''")
        filters.append(f"UPPER(LTRIM(RTRIM(COALESCE(proveedor, '')))) = '{token}'")
        work = _remove_span(work, supplier.start(), supplier.end())
    category = re.search(r"\b(?:de\s+)?(?:la\s+|el\s+)?categoria\s+([a-z0-9]+)\b", work)
    if category and category.group(1) in stop_tokens:
        category = None
    if category:
        token = category.group(1).upper().replace("'", "''")
        filters.append(f"UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) = '{token}'")
        work = _remove_span(work, category.start(), category.end())
    vendor_code = re.search(r"\bvendedor\s+(\d{1,6})\b", work)
    if vendor_code:
        filters.append(f"vendedor_codigo = '{vendor_code.group(1)}'")
        work = _remove_span(work, vendor_code.start(), vendor_code.end())
    else:
        vendor_name = re.search(
            r"\b(?:por|de|del)\s+vendedor\s+([a-z][a-z ]*?)(?="
            r"\s+(?:en|de|del|el|la|los|las|este|esta|ano|mes|semana|"
            r"noviembre|octubre|septiembre|agosto|julio|junio|mayo|abril|"
            r"marzo|febrero|enero|diciembre|20\d{2})\b|$)",
            work,
        )
        if vendor_name:
            name = vendor_name.group(1).strip()
            words = [
                item
                for item in name.split()
                if item
                not in {"en", "de", "del", "el", "la", "los", "las", "este", "esta"}
            ]
            if words:
                conditions = " AND ".join(
                    "UPPER(LTRIM(RTRIM(COALESCE(VendedorFactura, '')))) "
                    f"LIKE '%{item.upper().replace(chr(39), chr(39) * 2)}%'"
                    for item in words
                )
                filters.append(conditions)
                work = _remove_span(work, vendor_name.start(), vendor_name.end())
    for weekday, index in _GENERAL_WEEKDAYS.items():
        if re.search(rf"\b{weekday}\b", work):
            filters.append(f"{_GENERAL_WEEKDAY_INDEX} = {index}")
            work = re.sub(rf"\b{weekday}\b", " ", work)
            break
    return " ".join(work.split()), filters


def _general_parse_group(work: str) -> tuple[str | None, str]:
    for dim, pattern, _label in _GENERAL_DIM_ALIASES:
        match = re.search(
            rf"\b(?:por|cada)\s+(?:la\s+|el\s+|los\s+|las\s+)?(?:{pattern})\b",
            work,
        )
        if match:
            return dim, _remove_span(work, match.start(), match.end())
    monthly = re.search(r"\bmensual(?:es)?\b", work)
    if monthly:
        return "month", _remove_span(work, monthly.start(), monthly.end())
    return None, work


def _general_find_dimension(work: str) -> tuple[str | None, str]:
    found: list[tuple[int, str, str]] = []
    for match in _GENERAL_DIM_WORD_RE.finditer(work):
        token = match.group(1)
        if token.startswith(("sucursal", "sede")):
            dim = "branch"
        elif token.startswith("marca"):
            dim = "brand"
        elif token.startswith("proveedor"):
            dim = "supplier"
        elif token.startswith("vendedor"):
            dim = "vendor"
        elif token.startswith(("producto", "articulo")):
            dim = "product"
        elif token.startswith("categoria"):
            dim = "category"
        elif token.startswith("cliente"):
            dim = "customer"
        elif token.startswith("dia"):
            dim = "day"
        else:
            dim = "weekday"
        found.append((match.start(), dim, match.group(0)))
    if len(found) != 1:
        return None, work
    _start, dim, token = found[0]
    return dim, _remove(work, token)


def _general_parse_rank(work: str) -> tuple[int | None, str, str | None, str]:
    cue = re.search(
        r"\b(?:top|ranking|mayor(?:es)?|menor(?:es)?|mejor(?:es)?|peor(?:es)?|"
        r"mas\s+vendid[oa]s?|menos\s+vendid[oa]s?|primeros?|"
        r"con\s+mayor|con\s+menor|con\s+mejor|con\s+peor)\b",
        work,
    )
    if not cue:
        return None, "DESC", None, work
    dim, work = _general_find_dimension(work)
    if dim is None:
        return None, "DESC", None, work
    number = re.search(
        r"\b(?:top|los|las|primeros?|primer)\s*(\d{1,2}|"
        r"uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|veinte)\b",
        work,
    )
    if number is None:
        number = re.search(
            r"\b(\d{1,2}|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|"
            r"diez|veinte)\s+(?:productos?|articulos?|categorias?|"
            r"proveedores?|vendedores?|clientes?|marcas?|sucursal(?:es)?)\b",
            work,
        )
    count = 5
    if number:
        token = number.group(1)
        count = int(token) if token.isdigit() else _EXT_NUMBERS.get(token, 5)
        if not 1 <= count <= 20:
            return None, "DESC", None, work
    direction = (
        "ASC"
        if re.search(
            r"\b(?:menor(?:es)?|menos|peor(?:es)?|baja(?:s)?|ultimos?)\b", work
        )
        else "DESC"
    )
    for pattern in (
        r"\btop\b",
        r"\branking\b",
        r"\bprimer(?:o|os)?\b",
        r"\b(?:mayor(?:es)?|menor(?:es)?|mejor(?:es)?|peor(?:es)?)\b",
        r"\bmas\s+vendid[oa]s?\b",
        r"\bmenos\s+vendid[oa]s?\b",
        r"\b(?:los|las)\s+\d{1,2}\b",
        r"\b(?:uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|veinte)\b",
        r"\b\d{1,2}\b",
    ):
        work = re.sub(pattern, " ", work)
    return count, direction, dim, " ".join(work.split())


def _general_parse_metric(
    work: str, *, tax: str | None, rank: bool
) -> tuple[dict[str, object] | None, str]:
    text = work
    if re.search(r"\b(?:promedio|media)\b", text) and "ticket" not in text:
        return None, text
    count_cue = _count_entity(text)
    transactions = re.search(
        r"\b(?:numero|cantidad|cuantos?|cuantas?)\s+(?:de\s+)?"
        r"(?:transacciones|registros|movimientos)\b|\btransacciones\b",
        text,
    )
    has_count_word = bool(re.search(r"\b(?:cuantos?|cuantas?|numero)\b", text)) or bool(
        re.search(r"\bcantidad\s+de\b", text)
    )
    metric: str | None = None
    invoice_only = False
    count_kind = "documents"
    if re.search(r"\bmargen(?:es)?\b", text):
        if re.search(r"\b(?:costo|costos|utilidad|ganancia|iva|ventas?)\b", text):
            return None, text
        metric = "margin"
    elif re.search(r"\b(?:utilidad(?:es)?|ganancia(?:s)?)\b", text):
        if re.search(r"\b(?:costo|costos|iva)\b", text):
            return None, text
        metric = "profit"
    elif re.search(r"\bcostos?\b", text):
        if re.search(r"\b(?:utilidad|ganancia|iva|ventas?)\b", text):
            if not re.search(r"\bcostos?\s+de\s+ventas?\b", text):
                return None, text
        metric = "cost"
    elif re.search(r"\biva\b", text):
        metric = "tax"
    elif re.search(r"\bticket\b", text):
        if not re.search(r"\b(?:promedio|medio|media)\b", text):
            return None, text
        metric = "ticket"
        invoice_only = True
    elif count_cue is not None or (transactions and has_count_word):
        metric = "count"
        if count_cue == "invoices":
            invoice_only = True
            count_kind = "invoices"
        elif count_cue == "sales":
            invoice_only = True
            count_kind = "sales"
        elif transactions:
            count_kind = "transactions"
        else:
            count_kind = "documents"
    elif re.search(r"\bcantidad(?:es)?\b|\bunidades?\b", text) and not has_count_word:
        metric = "quantity"
    elif re.search(
        r"\b(?:facturacion|ventas?|vende|vendio|vendieron|vendimos|vendid[oa]s?)\b",
        text,
    ):
        metric = "sales"
    elif rank:
        metric = "sales"
    if metric is None:
        return None, text
    if metric in {"profit", "cost", "margin"} and tax == "con_iva":
        return None, text
    if metric in {"sales", "ticket"} and tax is None:
        tax = "con_iva"
    for word in (
        "margen",
        "margenes",
        "utilidad",
        "utilidades",
        "ganancia",
        "ganancias",
        "costo",
        "costos",
        "iva",
        "ticket",
        "promedio",
        "promedios",
        "medio",
        "media",
        "cantidad",
        "cantidades",
        "unidad",
        "unidades",
        "venta",
        "ventas",
        "vende",
        "vendio",
        "vendieron",
        "vendimos",
        "vendida",
        "vendidas",
        "vendido",
        "vendidos",
        "facturacion",
        "transaccion",
        "transacciones",
        "registro",
        "registros",
        "movimiento",
        "movimientos",
        "cuanto",
        "cuanta",
        "cuantos",
        "cuantas",
        "numero",
    ):
        text = re.sub(rf"\b{word}\b", " ", text)
    if metric == "count":
        text = re.sub(
            r"\b(?:de\s+)?(?:los\s+|las\s+|el\s+|la\s+)?"
            r"(?:facturas?|documentos?|comprobantes?|ventas?|transacciones?|"
            r"registros?|movimientos?)\b",
            " ",
            text,
        )
    info = {
        "metric": metric,
        "tax": tax or "con_iva",
        "invoice_only": invoice_only,
        "count_kind": count_kind,
    }
    return info, " ".join(text.split())


def _general_leftover_ok(work: str) -> bool:
    url = _GENERAL_METRIC_FRAMING | set(_MONTHS)
    return all(token in url for token in work.split() if token)


def _general_render_value(metric: dict[str, object]) -> str:
    kind = str(metric["metric"])
    tax = str(metric["tax"])
    if kind == "sales":
        column = "TotalSinIva" if tax == "sin_iva" else "TotalMasIva"
        return f"CAST(SUM({column}) AS decimal(18, 2))"
    if kind == "cost":
        return "CAST(SUM(ValorCosto) AS decimal(18, 2))"
    if kind == "profit":
        return "CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2))"
    if kind == "margin":
        return (
            "CAST(SUM(TotalSinIva - ValorCosto) / NULLIF(SUM(TotalSinIva), 0) "
            "AS decimal(18, 6))"
        )
    if kind == "tax":
        return "CAST(SUM(TotalMasIva - TotalSinIva) AS decimal(18, 2))"
    if kind == "quantity":
        return "CAST(SUM(Cantidad) AS decimal(18, 2))"
    if kind == "ticket":
        column = "TotalSinIva" if tax == "sin_iva" else "TotalMasIva"
        return f"CAST(SUM({column}) / NULLIF({_DOCS}, 0) AS decimal(18, 2))"
    if kind == "count":
        return _DOCS
    raise ValueError(f"unsupported general metric {kind}")


def _general_document_type_sql(ranges: list[tuple[str, str]]) -> str:
    start, end = ranges[0]
    where = (
        "DocumentosCodigo IN ('FED', 'FEF', 'FET') "
        f"AND Fecha >= '{start}' AND Fecha < '{end}' "
        f"AND DocumentosCodigo NOT IN ({excluded_document_sql_in_list()})"
    )
    description = (
        "CASE WHEN DocumentosCodigo = 'FED' THEN 'Factura Almacén' "
        "WHEN DocumentosCodigo = 'FEF' THEN 'Factura Florencia (Sika Center)' "
        "WHEN DocumentosCodigo = 'FET' THEN 'Factura Calle 5' "
        "ELSE DocumentosCodigo END"
    )
    return (
        "SELECT DocumentosCodigo AS Tipo_Documento, "
        f"{description} AS Descripcion, "
        "COUNT(*) AS Numero_Documentos, "
        "SUM(ImporteFactura) AS Ventas_Total, "
        "SUM(GananciaFactura) AS Ganancia_Total, "
        "AVG(CAST(ImporteFactura AS DECIMAL(28, 4))) AS Promedio_Por_Documento "
        "FROM (SELECT DocumentosCodigo, NumeroDocumento, "
        "SUM(TotalMasIva) AS ImporteFactura, "
        "SUM(TotalSinIva - ValorCosto) AS GananciaFactura "
        f"FROM banco_datos WHERE {where} "
        "GROUP BY DocumentosCodigo, NumeroDocumento) AS Facturas "
        "GROUP BY DocumentosCodigo ORDER BY Ventas_Total DESC"
    )


def _general_render(
    work: str,
    ranges: list[tuple[str, str]],
    filters: list[str],
    group_dim: str | None,
    rank_n: int | None,
    direction: str,
    metric: dict[str, object],
) -> str | None:
    if not _general_leftover_ok(work):
        return None
    kind = str(metric["metric"])
    invoice_only = bool(metric.get("invoice_only"))
    where_filters = list(filters)
    if group_dim == "document_type":
        invoice_only = True
    if kind == "count":
        count_kind = str(metric.get("count_kind"))
        if count_kind in {"invoices", "sales"}:
            invoice_only = True
        if str(metric.get("tax")) == "sin_iva":
            where_filters.append("TotalSinIva IS NOT NULL")
        elif str(metric.get("tax")) == "con_iva" and count_kind == "sales":
            where_filters.append("TotalMasIva IS NOT NULL")
    if group_dim is not None and rank_n is not None:
        where_filters.extend(_GENERAL_RANK_SQL.get(group_dim, ()))
    where = _where(
        ranges,
        where_filters,
        None,
        branch_negative=False,
        exclude_returns=False,
        invoice_only=invoice_only,
    )
    value_sql = _general_render_value(metric)
    if group_dim is None:
        if rank_n is not None:
            return None
        return f"SELECT {value_sql} AS valor FROM banco_datos WHERE {where}"
    key_sql, group_sql = _GENERAL_GROUP_SQL[group_dim]
    if group_dim == "category" and rank_n is not None:
        key_sql = "UPPER(LTRIM(RTRIM(categoria))) AS clave"
        group_sql = "UPPER(LTRIM(RTRIM(categoria)))"
    if group_dim == "supplier" and rank_n is None:
        key_sql = "UPPER(LTRIM(RTRIM(proveedor))) AS clave"
        group_sql = "UPPER(LTRIM(RTRIM(proveedor)))"
    if rank_n is not None:
        return (
            f"SELECT TOP {rank_n} {key_sql}, {value_sql} AS valor "
            f"FROM banco_datos WHERE {where} GROUP BY {group_sql} "
            f"ORDER BY valor {direction}, clave ASC"
        )
    return (
        f"SELECT {key_sql}, {value_sql} AS valor FROM banco_datos "
        f"WHERE {where} GROUP BY {group_sql} ORDER BY {group_sql} ASC"
    )


def _general_credit_sql(
    work: str, ranges: list[tuple[str, str]], filters: list[str]
) -> str | None:
    leftover = re.sub(
        r"\b(?:credito|contado|vs|versus|frente|comparacion|compara|comparar|"
        r"ventas?|a|con)\b",
        " ",
        work,
    )
    if not _general_leftover_ok(leftover):
        return None
    where = _where(ranges, filters, None, branch_negative=False, exclude_returns=False)
    return (
        "SELECT CASE WHEN DiasCredito = 0 THEN 'Contado' ELSE 'Credito' END AS clave, "
        "CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS valor "
        f"FROM banco_datos WHERE {where} "
        "GROUP BY CASE WHEN DiasCredito = 0 THEN 'Contado' ELSE 'Credito' END "
        "ORDER BY clave ASC"
    )


def _general_deterministic_sql(question: str) -> str | None:
    raw = _fold(question)
    if (
        not raw
        or _blocked(raw)
        or re.search(r"\b(?:o|solo|solamente)\b", raw)
        or semantic_conflict(question)
    ):
        return None
    work = raw
    if "sin iva" in work and "con iva" in work:
        return None
    tax: str | None = None
    if "sin iva" in work:
        tax = "sin_iva"
    elif "con iva" in work:
        tax = "con_iva"
    work = re.sub(r"\b(?:sin|con)\s+iva\b", " ", work)
    parsed_period = _general_parse_period(work)
    if parsed_period is None:
        return None
    work, ranges, period_kind = parsed_period
    parsed_filters = _general_parse_filters(work)
    if parsed_filters is None:
        return None
    work, filters = parsed_filters
    if re.search(r"\bcredito\b", raw) and re.search(r"\bcontado\b", raw):
        if re.search(r"\b(?:por|cada)\s+\w+", work):
            return None
        credit_work = re.sub(
            r"\b(?:compara|comparar|comparacion|vs|versus|frente)\b", " ", work
        )
        return _general_credit_sql(credit_work, ranges, filters)
    group_dim, work = _general_parse_group(work)
    if (
        any(item.startswith("DocumentosCodigo IN (") for item in filters)
        and group_dim != "branch"
    ):
        return None
    if group_dim == "month" and len(ranges) == 1:
        start = date.fromisoformat(ranges[0][0])
        end = date.fromisoformat(ranges[0][1])
        next_month = (
            date(start.year + 1, 1, 1)
            if start.month == 12
            else date(start.year, start.month + 1, 1)
        )
        if start.day == 1 and end == next_month:
            return None
    rank_n, direction, rank_dim, work = _general_parse_rank(work)
    if rank_dim is not None:
        if group_dim is not None and group_dim != rank_dim:
            return None
        group_dim = rank_dim
    if rank_n is not None and group_dim is None:
        return None
    if group_dim is None and period_kind == "last_days":
        group_dim = "day"
    metric, work = _general_parse_metric(work, tax=tax, rank=rank_n is not None)
    if metric is None:
        return None
    if (
        group_dim == "document_type"
        and rank_n is None
        and not filters
        and str(metric["metric"]) == "sales"
        and _general_leftover_ok(work)
    ):
        return _general_document_type_sql(ranges)
    return _general_render(work, ranges, filters, group_dim, rank_n, direction, metric)


@dataclass(frozen=True)
class DeterministicRoute:
    """One of supported SQL, explicit refusal, or unrecognized for model flow."""

    kind: str
    sql: str | None = None
    failure_kind: str | None = None
    message: str | None = None


class DeterministicRefusal(Exception):
    """Typed refusal raised before cache lookup or model invocation."""

    def __init__(self, failure_kind: str, message: str) -> None:
        super().__init__(message)
        self.failure_kind = failure_kind
        self.message = message


_FINANCIAL_HINT_RE = re.compile(
    r"\b(?:venta|ventas|vende|vendio|vendimos|vendieron|factur\w*|"
    r"costo|costos|margen|utilidad|ganancia|iva|ticket|valor|valores|"
    r"cantidad|cantidades|descuento|impuesto|neto|netos|bruto|brutos)\b"
)
_COMPARISON_RE = re.compile(r"\b(?:compara|comparar|comparacion|contra|versus|vs)\b")


def _ext_has_daily_average(raw: str) -> bool:
    return bool(
        re.search(r"\b(?:promedio|media)\b", raw) and re.search(r"\bdiari[oa]s?\b", raw)
    )


def _ext_has_unqualified_average(raw: str) -> bool:
    has_avg = bool(re.search(r"\b(?:promedio|media)\b", raw))
    if not has_avg:
        return False
    if "ticket" in raw and re.search(r"\b(?:promedio|medio)\b", raw):
        return False
    if _ext_has_daily_average(raw):
        return False
    return True


def _ext_conflicting_financial(raw: str) -> bool:
    semantics = _parse_aggregate_semantics(raw)
    if semantics is not None:
        return bool(semantics.conflict)
    if "sin iva" in raw and "con iva" in raw:
        return True
    has_cost = bool(re.search(r"\bcostos?\b", raw))
    has_sales = bool(_EXT_SALES_RE.search(raw))
    has_margin = bool(re.search(r"\bmargen(?:es)?\b", raw))
    has_profit = bool(re.search(r"\b(?:utilidad(?:es)?|ganancia(?:s)?)\b", raw))
    if has_cost and has_sales:
        return True
    if (has_margin or has_profit) and (has_cost or has_sales):
        return True
    if (
        has_sales
        and re.search(r"\biva\b", raw)
        and not ("sin iva" in raw or "con iva" in raw or "impuesto" in raw)
    ):
        return True
    return False


def deterministic_refusal(question: str) -> tuple[str, str] | None:
    """Return (failure_kind, Spanish message) for explicit unsupported shapes."""
    raw = _fold(question)
    if not raw or deterministic_sql(question) is not None:
        return None
    query = parse_business_query(question)
    if query.conflict:
        return (
            "unsupported",
            "La pregunta combina varios cálculos, métricas o entidades que no "
            "se pueden responder de forma completa en una sola consulta. "
            "Reformule un único cálculo soportado.",
        )
    explicit_period = _ext_parse_periods(raw) is not None or _periods(raw) is not None
    relative_period = bool(
        re.search(
            r"\b(?:este\s+(?:mes|ano)|(?:mes|ano)\s+actual|mes\s+pasado|"
            r"mes\s+anterior|ultimo\s+mes|ultimos?\s+\d{1,3}\s+dias?|"
            r"ano\s+en\s+curso)\b",
            raw,
        )
    )
    monthly = bool(re.search(r"\b(?:cada\s+mes|mensual(?:es)?)\b", raw))
    has_financial = bool(_FINANCIAL_HINT_RE.search(raw)) or _ext_financial_kind(raw)
    has_avg = _ext_has_unqualified_average(raw)
    has_minmax = bool(
        re.search(r"\b(?:minim[oa]s?|maxim[oa]s?|mediana|percentil\w*)\b", raw)
    )
    codes = {code for _start, _phrase, code in _ext_find_branches(raw)}
    comparison = bool(_COMPARISON_RE.search(raw))

    if monthly:
        if has_avg:
            return (
                "ambiguous",
                "La pregunta pide un promedio mensual sin indicar el denominador. "
                "Indique si es por día, por documento o por línea.",
            )
        if has_minmax:
            return (
                "ambiguous",
                "Indique si desea el mínimo o máximo por día, por documento o por línea.",
            )
        if len(codes) > 2 and comparison:
            return (
                "unsupported",
                "Solo se puede comparar hasta dos sucursales a la vez.",
            )
        if _ext_conflicting_financial(raw):
            return (
                "unsupported",
                "La combinación de métricas o tratamiento de IVA no está "
                "soportada para la consulta mensual.",
            )
        if _count_entity(raw) is not None:
            return (
                "unsupported",
                "El conteo solicitado no está soportado con esa agrupación o "
                "combinación de filtros.",
            )
        if has_financial or "ticket" in raw:
            return (
                "ambiguous",
                "Indique un periodo mensual cerrado y un único cálculo soportado.",
            )
        return None

    if has_avg and has_financial:
        return (
            "ambiguous",
            "La pregunta pide un promedio sin indicar el denominador. "
            "Indique si es por día, por documento o por línea.",
        )
    if has_minmax and has_financial:
        return (
            "ambiguous",
            "Indique si desea el mínimo o máximo por día, por documento o por línea.",
        )
    if len(codes) >= 3 and comparison:
        return (
            "unsupported",
            "Solo se puede comparar dos sucursales a la vez.",
        )
    if has_financial and _ext_conflicting_financial(raw):
        return (
            "unsupported",
            "La combinación de métricas o tratamiento de IVA no está soportada.",
        )
    if _count_entity(raw) is not None:
        return (
            "unsupported",
            "El conteo solicitado no está soportado con esa agrupación o "
            "combinación de filtros.",
        )
    semantics = _parse_aggregate_semantics(raw)
    if (
        has_financial
        and semantics is not None
        and semantics.aggregation in {"daily_average", "ticket"}
        and not re.search(r"\bpor\b", raw)
    ):
        return (
            "ambiguous",
            "El promedio diario o ticket solicitado requiere un periodo mensual "
            "cerrado y una única métrica soportada.",
        )
    if has_financial and explicit_period:
        if re.search(
            r"\bsin\s+(?:la\s+|el\s+)?(?:sucursal|sede|marca|proveedor|"
            r"articulo|producto|bodega|almacen|calle|sika|fed|fef|fet)\b",
            raw,
        ):
            return (
                "unsupported",
                "Los filtros de exclusión solicitados no están soportados en "
                "una consulta determinística.",
            )
        if re.search(r"\bcada\s+mes\b", raw):
            return (
                "ambiguous",
                "La agrupación por mes requiere un rango de más de un mes.",
            )
        if re.search(r"\b(?:cada|individual|individuales)\b", raw):
            return (
                "unsupported",
                "Esa agrupación o granularidad no está soportada con los filtros disponibles.",
            )
        if re.search(r"\b(?:negativ[oa]s?|positiv[oa]s?)\b", raw):
            return (
                "unsupported",
                "Ese filtro de signo no está soportado para la métrica solicitada.",
            )
        if re.search(r"\bfacturas?\b", raw) and not re.search(
            r"\b(?:cuantas?|numero|documentos?)\b", raw
        ):
            return (
                "unsupported",
                "Esa granularidad por factura no está soportada.",
            )
        if re.search(r"\bsolo\s+(?:de\s+)?(?:facturas|las\s+facturas)\b", raw):
            return (
                "unsupported",
                "Esa restricción de facturas no está soportada.",
            )
        if re.search(r"\bo\b", raw) or re.search(r"\by\b", raw):
            return (
                "unsupported",
                "La pregunta mezcla filtros o métricas que no se pueden combinar "
                "de forma determinística.",
            )
    business_words = re.search(
        r"\b(?:productos?|clientes?|marcas?|vendedores?|categorias?|"
        r"subcategorias?|facturas?|documentos?|proveedores?|sucursal(?:es)?|"
        r"bodegas?|sedes?|compras?|inventario|rotacion|utilidad|margen|"
        r"costo|ticket|ganancia|iva|transacciones?|desempeno)\b",
        raw,
    )
    if business_words or has_financial:
        if not (explicit_period or relative_period or monthly):
            return (
                "ambiguous",
                "Indique un periodo cerrado (mes, año, rango, «este mes», "
                "«este año» o «últimos N días») para responder la consulta.",
            )
        return (
            "unsupported",
            "Esa pregunta no está soportada por los cálculos determinísticos "
            "disponibles. Reformule con una métrica y agrupación soportadas.",
        )
    return None


def route_deterministic(question: str) -> DeterministicRoute:
    """Classify before cache lookup/model: sql, refusal, or unrecognized."""
    sql = deterministic_sql(question)
    if sql is not None:
        return DeterministicRoute("sql", sql=sql)
    refusal = deterministic_refusal(question)
    if refusal is not None:
        kind, message = refusal
        return DeterministicRoute("refusal", failure_kind=kind, message=message)
    return DeterministicRoute("unrecognized")
