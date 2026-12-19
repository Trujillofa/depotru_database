"""Structured Spanish BI query semantics and SQL completeness validation.

The parser is deliberately conservative: it represents what the question
asks for (metrics, aggregations, countable entities, tax mode, grouping) and
marks a query as conflicting whenever it cannot prove that one supported
calculation covers the whole request.  SQL is rejected when it does not contain
the evidence required by the parsed business query.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import cast
from zoneinfo import ZoneInfo

SEMANTIC_VERSION = "r29"

_EXT_SALES_RE = re.compile(r"\bventas?\b|\bvend(?:i|io|ida|ido|idas|idos|imos|ieron)\b")
_COUNT_SALES_RE = re.compile(
    r"\b(?:cuantas?|cuantos?|numero|cantidad)\s+(?:total\s+)?(?:de\s+)?ventas?\b"
)
_COUNT_DOCS_RE = re.compile(
    r"\b(?:cuantas?|cuantos?|numero|cantidad)\s+(?:total\s+)?(?:de\s+)?"
    r"documentos?(?:\s+de\s+ventas?)?\b"
)
_COUNT_INVOICES_RE = re.compile(
    r"\b(?:cuantas?|cuantos?|numero|cantidad)\s+(?:total\s+)?(?:de\s+)?"
    r"facturas?(?:\s+de\s+ventas?)?\b"
)
_QUANTITY_PHRASE_RE = re.compile(
    r"\bcantidad(?:es)?\s+(?:neta\s+|netas\s+)?vendid[ao]s?\b"
)

_ENTITY_WORDS: tuple[tuple[str, str], ...] = (
    ("sales", r"ventas?"),
    ("invoices", r"facturas?"),
    ("documents", r"documentos?|comprobantes?"),
    ("customers", r"clientes?|compradores?"),
    ("products", r"productos?|articulos?"),
    ("brands", r"marcas?"),
    ("categories", r"categorias?"),
    ("subcategories", r"subcategorias?"),
    ("vendors", r"vendedores?"),
    ("suppliers", r"proveedores?"),
    ("lines", r"lineas?"),
)
_COUNT_CUE = r"(?:cuantas?|cuantos?|numero|cantidad)"
_COUNT_MODIFIER_TOTAL = re.compile(r"\b(?:numero|cantidad)\s+total\s+de\b")
_COORDINATORS = (
    r"ademas\s+de|junto\s+con|al\s+igual\s+que|asi\s+como|tambien|" r"y|e|mas|pero"
)
_CLAUSE_SPLIT_RE = re.compile(
    r"[,;]+|\b(?:ademas\s+de|junto\s+con|al\s+igual\s+que|asi\s+como|"
    r"tambien|y|e|pero)\b|\bmas\b(?!\s+(?:de\b|que\b|vendid[oa]s?\b|"
    r"vendi[oa]s?\b|rentable|caro|barato|alto|bajo|frecuente|reciente|"
    r"grande|pequeno|importante))"
)

_BRANCH_PATTERNS: tuple[tuple[str, str], ...] = (
    ("sika center", "FEF"),
    ("almacen principal", "FED"),
    ("sede almacen", "FED"),
    ("calle 5", "FET"),
    ("fet", "FET"),
    ("fed", "FED"),
    ("fef", "FEF"),
)


@dataclass(frozen=True)
class AggregateSemantics:
    """Independent annotation of aggregation, metric, tax, denominator, grouping."""

    aggregation: str
    metrics: tuple[str, ...]
    tax: str
    conflict: bool
    operations: tuple[str, ...] = ()
    denominator: str | None = None
    grouping: str | None = None
    count_entities: tuple[str, ...] = ()


@dataclass(frozen=True)
class MetricExpression:
    """One requested business calculation."""

    metric: str
    aggregation: str
    tax_mode: str = "none"
    entity: str | None = None
    denominator: str | None = None
    grouping: str | None = None
    special: str | None = None
    source_span: tuple[int, int] | None = None


@dataclass(frozen=True)
class BusinessQuery:
    """Structured interpretation before SQL generation."""

    raw: str
    normalized: str
    expressions: tuple[MetricExpression, ...]
    operations: tuple[str, ...]
    tax_mode: str
    tax_conflict: bool
    count_entities: tuple[str, ...]
    conflict: bool
    reason: str | None = None
    grouping: str | None = None
    branches: tuple[str, ...] = ()
    branch_exclude: bool = False
    periods: tuple[tuple[str, str], ...] = ()
    period_kind: str = "unspecified"
    relative_period: str | None = None
    filters: tuple[tuple[str, str], ...] = ()
    comparison: str | None = None
    rank: int | None = None
    rank_direction: str | None = None
    output_shape: str | None = None
    version: str = SEMANTIC_VERSION


def _lower_no_accents(text: str) -> str:
    value = (text or "").lower()
    for src, dst in (
        ("á", "a"),
        ("é", "e"),
        ("í", "i"),
        ("ó", "o"),
        ("ú", "u"),
        ("ü", "u"),
        ("ñ", "n"),
    ):
        value = value.replace(src, dst)
    return value


def fold_text(text: str) -> str:
    value = _lower_no_accents(text)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def _split_clauses(question: str) -> list[str]:
    """Split coordinated clauses while dropping punctuation-only fragments."""
    text = _lower_no_accents(question or "")
    parts = _CLAUSE_SPLIT_RE.split(text)
    clauses = [fold_text(part) for part in parts]
    return [clause for clause in clauses if clause]


def _clean_entity_text(text: str) -> str:
    value = re.sub(r"\bcostos?\s+de\s+ventas?\b", " ", text)
    value = re.sub(
        r"\b(documentos?|facturas?|comprobantes?)\s+de\s+ventas?\b",
        r"\1",
        value,
    )
    return value


def _count_cue_entities(clause: str) -> tuple[str, ...]:
    cleaned = _clean_entity_text(clause)
    found: list[str] = []
    for name, words in _ENTITY_WORDS:
        cue = (
            rf"\b{_COUNT_CUE}\s+(?:total\s+)?(?:de\s+)?"
            rf"(?:los\s+|las\s+|el\s+|la\s+)?(?:{words})\b"
        )
        distinct = rf"\b(?:{words})\s+(?:distintas?|distintos?)\b"
        if re.search(cue, cleaned) or re.search(distinct, cleaned):
            found.append(name)
    return tuple(found)


def _bare_entity_mentions(clause: str) -> tuple[str, ...]:
    cleaned = _clean_entity_text(clause)
    found: list[str] = []
    for name, words in _ENTITY_WORDS:
        if re.search(rf"\b(?:{words})\b", cleaned):
            found.append(name)
    return tuple(found)


def extract_count_entities(text: str) -> tuple[str, ...]:
    """Return every countable entity in count context, including coordinated tails."""
    clauses = _split_clauses(_clean_entity_text(text))
    entities: list[str] = []
    carry_count = False
    for clause in clauses:
        direct = _count_cue_entities(clause)
        if direct:
            for entity in direct:
                if entity not in entities:
                    entities.append(entity)
            carry_count = True
            continue
        if carry_count and not _explicit_total_present(clause):
            mentions = _bare_entity_mentions(clause)
            if mentions:
                for entity in mentions:
                    if entity not in entities:
                        entities.append(entity)
                carry_count = True
                continue
        carry_count = False
    return tuple(entities)


def _count_entity(text: str) -> str | None:
    """Legacy single-entity resolver used by deterministic SQL builders."""
    if _COUNT_INVOICES_RE.search(text):
        return "invoices"
    if _COUNT_DOCS_RE.search(text):
        return "documents"
    if _COUNT_SALES_RE.search(text):
        return "sales"
    return None


def _semantic_tax(text: str) -> tuple[str, bool]:
    explicit_sin = "sin iva" in text
    explicit_con = "con iva" in text
    residual = re.sub(r"\b(?:sin|con)\s+iva\b", " ", text)
    bare_iva = bool(re.search(r"\biva\b", residual))
    if explicit_sin and explicit_con:
        return "conflict", bare_iva
    if explicit_sin:
        return "sin_iva", bare_iva
    if explicit_con:
        return "con_iva", bare_iva
    return "none", bare_iva


def _explicit_total_present(text: str) -> bool:
    """Detect an explicitly requested total, not a count modifier."""
    cleaned = _COUNT_MODIFIER_TOTAL.sub(" ", text)
    return bool(re.search(r"\b(?:total|totales|suma|sumar|sumando)\b", cleaned))


def _sales_is_tax_context(text: str) -> bool:
    """True only when all sales mentions belong to an IVA tax expression.

    This makes word order irrelevant: 'IVA y el total de ventas' and
    'Ventas y el IVA de las ventas' both contain sales outside the tax phrase
    and are therefore compound requests, while 'IVA de las ventas' remains one
    tax calculation.
    """
    sales_matches = list(re.finditer(r"\bventas?\b", text))
    if not sales_matches:
        return False
    covered: list[tuple[int, int]] = []
    for match in re.finditer(r"\biva\b", text):
        prefix = text[max(0, match.start() - 12) : match.start()]
        if re.search(r"\b(?:sin|con)\s*$", prefix):
            continue
        tail = text[match.end() :]
        boundary = re.search(
            rf"\b(?:{_COORDINATORS}|contra|versus|vs)\b",
            tail,
        )
        clause_tail = tail[: boundary.start()] if boundary else tail
        complement = re.search(
            r"\b(?:de|del|en|sobre|por)\s+"
            r"(?:(?:las?|los?|el|la|lo)\s+)?"
            r"(?:total\s+de\s+)?"
            r"(?:(?:las?|los?|el|la|lo)\s*)?ventas?\b",
            clause_tail,
        )
        if complement:
            covered.append((match.start(), match.end() + complement.end()))
    if not covered:
        return False
    return all(
        any(start <= sale.start() and sale.end() <= end for start, end in covered)
        for sale in sales_matches
    )


def analyze_semantics(text: str) -> AggregateSemantics | None:
    """Analyze normalized text into independent semantic dimensions."""
    if not text:
        return None
    count_entity = _count_entity(text)
    count_entities = extract_count_entities(text)
    count_entity_conflict = len(set(count_entities)) > 1
    tax, bare_iva = _semantic_tax(text)

    sales_text = re.sub(r"\bcostos?\s+de\s+ventas?\b", " ", text)
    quantity = False
    if count_entity is None:
        if _QUANTITY_PHRASE_RE.search(text) or re.search(
            r"\bcantidad(?:es)?\s+netas?\b", text
        ):
            quantity = True
        else:
            qclean = re.sub(
                r"\bcantidad(?:es)?\s+(?:negativ|positiv)[oa]s?\b", " ", text
            )
            if re.search(r"\bcantidad\b", qclean) and not re.search(
                r"\b(?:lineas?|productos?)\b", qclean
            ):
                quantity = True
    if quantity:
        sales_text = _QUANTITY_PHRASE_RE.sub(" ", sales_text)
        sales_text = re.sub(r"\bcantidad(?:es)?\s+netas?\b", " ", sales_text)
    if count_entity == "documents":
        sales_text = re.sub(
            r"\b(?:documentos?|facturas?)\s+(?:de\s+)?ventas?\b", " ", sales_text
        )

    has_sales = bool(_EXT_SALES_RE.search(sales_text))
    has_cost = bool(re.search(r"\bcostos?\b", text))
    has_profit = bool(re.search(r"\b(?:utilidad(?:es)?|ganancia(?:s)?)\b", text))
    has_margin = bool(re.search(r"\bmargen(?:es)?\b", text))
    sales_is_tax_context = _sales_is_tax_context(sales_text)

    metrics: list[str] = []

    def add_metric(name: str) -> None:
        if name not in metrics:
            metrics.append(name)

    if bare_iva:
        add_metric("tax")
        if has_sales and not sales_is_tax_context:
            add_metric("sales")
        if has_cost:
            add_metric("cost")
        if has_profit:
            add_metric("profit")
        if has_margin:
            add_metric("margin")
        if quantity:
            add_metric("quantity")
        if count_entity is not None:
            add_metric("sales" if count_entity != "documents" else "documents")
    else:
        if has_sales or count_entity in {"sales", "invoices"}:
            add_metric("sales")
        if has_cost:
            add_metric("cost")
        if has_profit:
            add_metric("profit")
        if has_margin:
            add_metric("margin")
        if quantity:
            add_metric("quantity")
        if count_entity == "documents":
            add_metric("documents")

    if not metrics and "ticket" in text:
        add_metric("sales")
    if (
        not metrics
        and ("sin iva" in text or "con iva" in text)
        and re.search(r"\b(?:valor|importe)\b", text)
    ):
        add_metric("sales")
    if not metrics and re.search(r"\bcantidades?\s+negativ[oa]s?\b", text):
        add_metric("quantity")
    if not metrics:
        return None

    has_avg = bool(re.search(r"\b(?:promedio|media)\b", text))
    daily_avg = has_avg and bool(re.search(r"\bdiari[oa]s?\b", text))
    ticket = "ticket" in text and bool(re.search(r"\b(?:promedio|medio)\b", text))
    minmax = bool(
        re.search(r"\b(?:minim[oa]s?|maxim[oa]s?|mediana|percentil\w*)\b", text)
    )
    operations: list[str] = []
    if count_entity is not None:
        operations.append("count")
    if _explicit_total_present(text):
        operations.append("sum")
    if daily_avg:
        operations.append("daily_average")
    if ticket:
        operations.append("ticket")
    if has_avg and not daily_avg and not ticket:
        operations.append("average")
    if minmax:
        operations.append("minmax")
    if not operations:
        operations.append("margin_ratio" if metrics == ["margin"] else "sum")

    if len(operations) == 1:
        aggregation = operations[0]
    else:
        aggregation = "compound"
    conflict = (
        tax == "conflict"
        or len(metrics) != 1
        or len(operations) != 1
        or count_entity_conflict
    )
    if len(metrics) == 1 and len(operations) == 1:
        metric = metrics[0]
        aggregation = operations[0]
        if bare_iva and tax in {"sin_iva", "con_iva"}:
            conflict = True
        if metric in {"cost", "quantity", "tax"} and tax in {"sin_iva", "con_iva"}:
            conflict = True
        if metric in {"profit", "margin"} and tax == "con_iva":
            conflict = True
        if metric == "documents" and tax in {"sin_iva", "con_iva"}:
            conflict = True
        if aggregation == "ticket" and metric != "sales":
            conflict = True
        if aggregation == "daily_average" and metric in {"margin"}:
            conflict = True
        if aggregation == "count" and metric not in {"sales", "documents"}:
            conflict = True

    denominator = None
    if len(operations) == 1:
        denominator = {
            "ticket": "document",
            "daily_average": "day",
            "average": "unspecified",
            "margin_ratio": "sales",
        }.get(operations[0])
    grouping = None
    if re.search(r"\b(?:cada\s+mes|mensual(?:es)?|por\s+mes)\b", text):
        grouping = "month"
    elif "cada sucursal" in text:
        grouping = "branch"
    elif "cada categoria" in text:
        grouping = "category"
    return AggregateSemantics(
        aggregation=aggregation,
        metrics=tuple(metrics),
        tax=tax,
        conflict=conflict,
        operations=tuple(operations),
        denominator=denominator,
        grouping=grouping,
        count_entities=count_entities,
    )


def _parse_aggregate_semantics(text: str) -> AggregateSemantics | None:
    return analyze_semantics(text)


def _extract_branches(text: str) -> tuple[str, ...]:
    found: list[str] = []
    occupied: list[tuple[int, int]] = []
    for phrase, code in sorted(_BRANCH_PATTERNS, key=lambda item: -len(item[0])):
        for match in re.finditer(rf"\b{re.escape(phrase)}\b", text):
            if any(
                not (match.end() <= left or match.start() >= right)
                for left, right in occupied
            ):
                continue
            occupied.append((match.start(), match.end()))
            if code not in found:
                found.append(code)
    return tuple(sorted(found))


def _has_quantity_phrase(text: str) -> bool:
    if _QUANTITY_PHRASE_RE.search(text) or re.search(
        r"\bcantidad(?:es)?\s+netas?\b", text
    ):
        return True
    qclean = re.sub(r"\bcantidad(?:es)?\s+(?:negativ|positiv)[oa]s?\b", " ", text)
    return bool(
        re.search(r"\bcantidad\b", qclean)
        and not re.search(r"\b(?:lineas?|productos?)\b", qclean)
    )


def _clause_has_component(clause: str, carry_count: bool) -> bool:
    if not clause:
        return False
    if _count_cue_entities(clause):
        return True
    if (
        carry_count
        and not _explicit_total_present(clause)
        and _bare_entity_mentions(clause)
    ):
        return True
    if _bare_entity_mentions(clause) and re.search(
        r"\b(?:facturas?|documentos?|comprobantes?|clientes?|productos?|articulos?)\b",
        _clean_entity_text(clause),
    ):
        return True
    tax, bare_iva = _semantic_tax(clause)
    if bare_iva or tax == "conflict":
        return True
    sales_text = re.sub(r"\bcostos?\s+de\s+ventas?\b", " ", clause)
    if count_entity := _count_entity(clause):
        if count_entity == "documents":
            sales_text = re.sub(
                r"\b(?:documentos?|facturas?)\s+(?:de\s+)?ventas?\b", " ", sales_text
            )
    if (
        _EXT_SALES_RE.search(sales_text)
        or re.search(r"\bcostos?\b", clause)
        or re.search(r"\b(?:utilidad(?:es)?|ganancia(?:s)?)\b", clause)
        or re.search(r"\bmargen(?:es)?\b", clause)
        or _has_quantity_phrase(clause)
        or _explicit_total_present(clause)
        or re.search(
            r"\b(?:promedio|media|ticket|minim[oa]s?|maxim[oa]s?|mediana|percentil\w*)\b",
            clause,
        )
    ):
        return True
    return False


def _special_expression(
    clause: str, local: AggregateSemantics | None
) -> MetricExpression | None:
    tax_mode = local.tax if local is not None else "none"
    if re.search(
        r"\b(?:cuantas?|cuantos?|numero|cantidad)\s+"
        r"(?:total\s+)?(?:de\s+)?(?:los\s+|las\s+|el\s+|la\s+)?productos?\b",
        clause,
    ) and re.search(r"\b(?:utilidad|ganancia)\b.*\bnegativ", clause):
        return MetricExpression(
            metric="profit",
            aggregation="count",
            tax_mode=tax_mode,
            entity="products",
            special="negative_profit_products",
        )
    if re.search(
        r"\b(?:cuantas?|cuantos?|numero|cantidad)\s+"
        r"(?:total\s+)?(?:de\s+)?(?:los\s+|las\s+|el\s+|la\s+)?lineas?\b",
        clause,
    ) and re.search(r"cantidad.*negativ", clause):
        return MetricExpression(
            metric="quantity",
            aggregation="count",
            tax_mode=tax_mode,
            entity="lines",
            special="negative_lines",
        )
    return None


def _clause_expressions(
    clause: str,
    carry_count: bool,
) -> tuple[list[MetricExpression], bool]:
    direct_entities = _count_cue_entities(clause)
    local = analyze_semantics(clause)
    special = _special_expression(clause, local)
    if special is not None:
        return [special], False
    if direct_entities or (
        carry_count
        and not _explicit_total_present(clause)
        and _bare_entity_mentions(clause)
    ):
        entities = direct_entities or _bare_entity_mentions(clause)
        expressions = [
            MetricExpression(
                metric=entity,
                aggregation="count",
                tax_mode=local.tax if local is not None else "none",
                entity=entity,
                grouping=local.grouping if local is not None else None,
            )
            for entity in entities
        ]
        return expressions, True
    if local is not None:
        operations = local.operations or (local.aggregation,)
        if len(local.metrics) == 1 and len(operations) == 1:
            entity = local.count_entities[0] if len(local.count_entities) == 1 else None
            metric = (
                entity if local.aggregation == "count" and entity else local.metrics[0]
            )
            return (
                [
                    MetricExpression(
                        metric=metric,
                        aggregation=local.aggregation,
                        tax_mode=local.tax,
                        entity=entity,
                        denominator=local.denominator,
                        grouping=local.grouping,
                    )
                ],
                False,
            )
        expressions = [
            MetricExpression(
                metric=metric,
                aggregation=operation,
                tax_mode=local.tax,
                entity=local.count_entities[0]
                if len(local.count_entities) == 1
                else None,
                grouping=local.grouping,
            )
            for metric in local.metrics
            for operation in operations
        ]
        return expressions, False
    if _explicit_total_present(clause):
        return [MetricExpression(metric="unspecified", aggregation="sum")], False
    return [], False


_MONTH_NUMBERS: dict[str, int] = {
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
_WEEKDAY_NAMES: dict[str, str] = {
    "lunes": "monday",
    "martes": "tuesday",
    "miercoles": "wednesday",
    "jueves": "thursday",
    "viernes": "friday",
    "sabado": "saturday",
    "domingo": "sunday",
}
_NUMBER_WORDS: dict[str, int] = {
    "un": 1,
    "uno": 1,
    "una": 1,
    "dos": 2,
    "tres": 3,
    "cuatro": 4,
    "cinco": 5,
    "seis": 6,
    "siete": 7,
    "ocho": 8,
    "nueve": 9,
    "diez": 10,
    "once": 11,
    "doce": 12,
    "quince": 15,
    "veinte": 20,
}


def _semantic_today() -> date:
    return datetime.now(ZoneInfo("America/Bogota")).date()


def _month_window(year: int, month: int) -> tuple[str, str]:
    start = date(year, month, 1)
    if month == 12:
        end = date(year + 1, 1, 1)
    else:
        end = date(year, month + 1, 1)
    return start.isoformat(), end.isoformat()


def _parse_period_requirements(
    text: str, grouping: str | None
) -> tuple[tuple[tuple[str, str], ...], str, str | None]:
    """Extract exact closed date windows or an explicit relative period."""
    today = _semantic_today()
    months = "|".join(_MONTH_NUMBERS)

    range_match = re.search(
        rf"\b(?:entre\s+el|del)\s+(\d{{1,2}})\s+(?:y|al)\s+(?:el\s+)?"
        rf"(\d{{1,2}})\s+de\s+({months})\s+(?:de\s+)?(20\d{{2}})\b",
        text,
    )
    if range_match:
        first, last, month_name, year_text = range_match.groups()
        year, month = int(year_text), _MONTH_NUMBERS[month_name]
        first_day, last_day = int(first), int(last)
        if 1 <= first_day <= last_day <= 31:
            try:
                start = date(year, month, first_day)
                end = date(year, month, last_day) + timedelta(days=1)
                return ((start.isoformat(), end.isoformat()),), "windows", None
            except ValueError:
                pass

    trend_match = re.search(
        rf"\bcada\s+mes\s+de\s+(20\d{{2}})\s+hasta\s+({months})\b", text
    )
    if trend_match:
        year = int(trend_match.group(1))
        last_month = _MONTH_NUMBERS[trend_match.group(2)]
        start = date(year, 1, 1)
        end = (
            date(year + 1, 1, 1) if last_month == 12 else date(year, last_month + 1, 1)
        )
        return ((start.isoformat(), end.isoformat()),), "windows", None

    monthly_year = re.search(r"\bcada\s+mes\s+(?:de|del\s+ano)\s+(20\d{2})\b", text)
    if monthly_year:
        year = int(monthly_year.group(1))
        start = date(year, 1, 1)
        if year < today.year:
            end = date(year + 1, 1, 1)
        elif year == today.year:
            end = date(year, today.month, 1)
        else:
            return (), "unspecified", None
        if end <= start:
            return (), "relative", None
        return ((start.isoformat(), end.isoformat()),), "windows", None

    month_matches = list(re.finditer(rf"\b({months})\s+(?:de\s+)?(20\d{{2}})\b", text))
    if month_matches:
        windows: list[tuple[str, str]] = []
        for found in month_matches:
            window = _month_window(int(found.group(2)), _MONTH_NUMBERS[found.group(1)])
            if window not in windows:
                windows.append(window)
        return tuple(windows), "windows", None

    year_matches = list(re.finditer(r"\bano\s+(?:de\s+)?(20\d{2})\b", text))
    if not year_matches:
        year_matches = list(re.finditer(r"\b(20\d{2})\b", text))
    if year_matches:
        windows = []
        for found in year_matches:
            year = int(found.group(1))
            window = (f"{year:04d}-01-01", f"{year + 1:04d}-01-01")
            if window not in windows:
                windows.append(window)
        return tuple(windows), "windows", None

    last_days = re.search(r"\bultimos?\s+(\d{1,3})\s+dias?\b", text)
    if last_days:
        return (), "relative", f"last_{int(last_days.group(1))}_days"
    if any(token in text for token in ("este ano", "ano actual", "ytd")):
        return (), "relative", "current_year"
    if any(token in text for token in ("este mes", "este periodo")):
        return (), "relative", "current_month"
    if any(token in text for token in ("mes pasado", "ultimo mes", "mes anterior")):
        return (), "relative", "previous_month"
    if "comparando anos" in text or "comparacion de anos" in text:
        return (), "relative", "compare_years"
    return (), ("monthly" if grouping == "month" else "unspecified"), None


def _parse_ranking(text: str) -> tuple[str | None, int | None, str | None]:
    """Return ranking dimension, explicit limit, and direction when requested."""
    ranking_cue = re.search(
        r"\b(?:top|ranking|mayor(?:es)?|menor(?:es)?|mejor(?:es)?|"
        r"peor(?:es)?|primeros?|mas\s+vendid[oa]s?|menos\s+vendid[oa]s?|"
        r"con\s+mayor|con\s+menor|con\s+mejor|con\s+peor|"
        r"vendid[oa]s?\s+en\s+inventario|inventario\s+vendido)\b",
        text,
    )
    if not ranking_cue:
        return None, None, None
    dimension: str | None = None
    for name, pattern in (
        ("customer", r"\bclientes?\b"),
        ("vendor", r"\bvendedores?\b"),
        ("supplier", r"\bproveedores?\b"),
        ("category", r"\bcategorias?\b"),
        ("product", r"\b(?:productos?|articulos?)\b"),
        ("brand", r"\bmarcas?\b"),
    ):
        if re.search(pattern, text):
            dimension = name
            break
    if dimension is None:
        return None, None, None
    direction = (
        "asc"
        if re.search(
            r"\b(?:menor(?:es)?|peor(?:es)?|menos\s+vendid[oa]s?|"
            r"menor\s+(?:venta|utilidad|facturacion|margen))\b",
            text,
        )
        else "desc"
    )
    rank: int | None = None
    top = re.search(r"\btop\s+(\d{1,3}|" + "|".join(_NUMBER_WORDS) + r")\b", text)
    if top:
        token = top.group(1)
        rank = int(token) if token.isdigit() else _NUMBER_WORDS[token]
    if rank is None:
        number = re.search(
            r"\b(?:los|las)?\s*(\d{1,3}|" + "|".join(_NUMBER_WORDS) + r")\s+"
            r"(?:productos?|categorias?|proveedores?|clientes?|vendedores?|marcas?)\b",
            text,
        )
        if number:
            token = number.group(1)
            rank = int(token) if token.isdigit() else _NUMBER_WORDS[token]
    if rank is not None and not (1 <= rank <= 100):
        rank = None
    return dimension, rank, direction


def _detect_grouping(
    text: str, base_grouping: str | None, ranking_dimension: str | None
) -> str | None:
    if base_grouping:
        return base_grouping
    if ranking_dimension:
        return ranking_dimension
    if re.search(
        r"\b(?:cada\s+mes|por\s+mes|mes\s+a\s+mes|al\s+mes|mensual(?:es)?)\b", text
    ):
        return "month"
    if re.search(r"\b(?:cada|por)\s+(?:sucursal(?:es)?|sede(?:s)?)\b", text):
        return "branch"
    if re.search(r"\b(?:cada|por)\s+categoria(?:s)?\b", text):
        return "category"
    if re.search(r"\b(?:cada|por)\s+marca(?:s)?\b", text):
        return "brand"
    if re.search(r"\b(?:cada|por)\s+vendedor(?:es)?\b", text):
        return "vendor"
    if re.search(r"\b(?:cada|por)\s+proveedor(?:es)?\b", text):
        return "supplier"
    if re.search(r"\b(?:cada|por)\s+producto(?:s)?\b", text):
        return "product"
    if re.search(r"\b(?:cada|por)\s+cliente(?:s)?\b", text):
        return "customer"
    if re.search(r"\b(?:cada|por)\s+dia(?:s)?\b", text):
        return "day"
    if "dia de la semana" in text or "dias de la semana" in text:
        return "weekday"
    if re.search(r"\bpor\s+tipo\s+de\s+documento\b|\bpor\s+documento\b", text):
        return "document_type"
    if re.search(r"\bpor\s+(?:almacen|bodega)\b", text):
        return "warehouse"
    if re.search(r"\bultimos?\s+\d{1,3}\s+dias?\b", text):
        return "day"
    if re.search(r"\bcredito\b.*\b(?:vs|versus|frente\s+a|compar)", text):
        return "credit_type"
    if re.search(r"\ben\s+flo\b", text):
        return "warehouse"
    if re.search(
        r"\bventas?\s+de\s+productos?\s+[a-z0-9]+" r"(?:\s+o\s+[a-z0-9]+)?\s*$",
        text,
    ):
        return "brand"
    if re.search(r"\bventas?\s+de\s+[a-z0-9]+\s*$", text):
        return "brand"
    return None


def _parse_filters(text: str) -> tuple[tuple[tuple[str, str], ...], bool]:
    filters: list[tuple[str, str]] = []
    for found in re.finditer(r"\bmarca\s+([a-z0-9]{2,})\b", text):
        token = found.group(1)
        if token not in {
            "con",
            "sin",
            "de",
            "del",
            "la",
            "el",
            "los",
            "las",
            "que",
            "en",
            "por",
            "para",
            "cada",
            "distintas",
            "distintos",
        }:
            prefix = text[max(0, found.start() - 4) : found.start()]
            kind = "brand_excluded" if prefix.rstrip().endswith("sin") else "brand"
            filters.append((kind, token.upper()))
    for found in re.finditer(r"\bproveedor\s+([a-z0-9]{2,})\b", text):
        token = found.group(1)
        if token not in {"con", "sin", "de", "del", "el", "la", "que"}:
            prefix = text[max(0, found.start() - 4) : found.start()]
            kind = (
                "supplier_excluded" if prefix.rstrip().endswith("sin") else "supplier"
            )
            filters.append((kind, token.upper()))
    for found in re.finditer(r"\bcliente\s+([a-z0-9]{2,})\b", text):
        token = found.group(1)
        if token not in {
            "con",
            "sin",
            "de",
            "del",
            "el",
            "la",
            "que",
            "distintos",
            "distintas",
            "principal",
        }:
            filters.append(("customer", token.upper()))
    if "con categoria informada" in text:
        filters.append(("category", "present"))
    elif "sin categoria informada" in text:
        filters.append(("category", "missing"))
    if re.search(r"\bcantidades?\s+negativ[oa]s?\b|\bdevuelto\b", text):
        filters.append(("quantity", "negative"))
    if re.search(r"\bcantidades?\s+positiv[oa]s?\b", text):
        filters.append(("quantity", "positive"))
    for word, canonical in _WEEKDAY_NAMES.items():
        if re.search(rf"\b{word}\b", text):
            filters.append(("weekday", canonical))
            break

    branch_phrase = r"almacen\s+principal|calle\s+5|sika\s+center|" r"fef|fed|fet"
    branch_exclude = bool(
        re.search(
            rf"\bsin\s+(?:la\s+)?(?:sucursal\s+|sede\s+)?(?:{branch_phrase})\b", text
        )
    )
    return tuple(dict.fromkeys(filters)), branch_exclude


def _parse_output_shape(text: str) -> str | None:
    if "j3system" in text:
        if re.search(r"\b(?:agrupadas?|por\s+bodega|por\s+almacen|group)\b", text):
            return "j3system_warehouse_summary"
        return "j3system_rows"
    if re.search(r"\bque\s+sucursales?\b.*\btuvieron\s+lineas?\b", text):
        return "branch_set"
    if "conjunto anonimizado de clientes" in text:
        return "anonymous_customers"
    if re.search(
        r"\bclientes?\b.*\bal\s+menos\s+(?:dos|tres|cuatro|cinco|seis|"
        r"siete|ocho|nueve|diez|\d+)\s+documentos?\b",
        text,
    ):
        return "frequent_customers"
    return None


def parse_business_query(question: str) -> BusinessQuery:
    """Build an immutable semantic interpretation of a Spanish question."""
    normalized = fold_text(question)
    if not normalized:
        return BusinessQuery(
            raw=question,
            normalized="",
            expressions=(),
            operations=(),
            tax_mode="none",
            tax_conflict=False,
            count_entities=(),
            conflict=False,
        )
    semantics = analyze_semantics(normalized)
    count_entities = extract_count_entities(normalized)
    if semantics is not None:
        count_entities = semantics.count_entities
    tax_mode, _bare = _semantic_tax(normalized)
    tax_conflict = tax_mode == "conflict"
    conflict = bool(semantics is not None and semantics.conflict)
    reason: str | None = None
    if semantics is not None and semantics.conflict:
        if len(semantics.metrics) != 1:
            reason = "multiple_metrics"
        elif len(semantics.operations) != 1:
            reason = "multiple_operations"
        elif tax_conflict:
            reason = "conflicting_tax"
        else:
            reason = "conflicting_entities"
    if len(set(count_entities)) > 1:
        conflict = True
        reason = reason or "multiple_count_entities"

    clauses = _split_clauses(question)
    expressions: list[MetricExpression] = []
    component_count = 0
    carry_count = False
    for clause in clauses:
        carry_allowed = carry_count and not _explicit_total_present(clause)
        has_component = _clause_has_component(clause, carry_allowed)
        clause_exprs, did_count = _clause_expressions(clause, carry_allowed)
        if has_component:
            component_count += 1
        expressions.extend(clause_exprs)
        if did_count:
            carry_count = True
        elif not carry_count:
            carry_count = False
        else:
            carry_count = False
    if component_count >= 2:
        conflict = True
        reason = reason or "coordinated_calculations"

    if not expressions and semantics is not None and semantics.metrics:
        entity = (
            semantics.count_entities[0] if len(semantics.count_entities) == 1 else None
        )
        metric = (
            entity
            if semantics.aggregation == "count" and entity
            else semantics.metrics[0]
        )
        expressions.append(
            MetricExpression(
                metric=metric,
                aggregation=semantics.aggregation,
                tax_mode=semantics.tax,
                entity=entity,
                denominator=semantics.denominator,
                grouping=semantics.grouping,
            )
        )
    # If an operation-only clause (e.g. "total y promedio diario de ventas")
    # precedes the clause carrying the metric, inherit the single metric.
    non_placeholder = [
        expr.metric for expr in expressions if expr.metric != "unspecified"
    ]
    if len(set(non_placeholder)) == 1:
        inherited = non_placeholder[0]
        expressions = [
            MetricExpression(
                metric=inherited if expr.metric == "unspecified" else expr.metric,
                aggregation=expr.aggregation,
                tax_mode=expr.tax_mode,
                entity=expr.entity,
                denominator=expr.denominator,
                grouping=expr.grouping,
                special=expr.special,
                source_span=expr.source_span,
            )
            for expr in expressions
        ]
    expression_counts = tuple(
        dict.fromkeys(
            expr.entity
            for expr in expressions
            if expr.aggregation == "count" and expr.entity is not None
        )
    )
    if len(expression_counts) > len(count_entities):
        count_entities = expression_counts
        if len(set(count_entities)) > 1:
            conflict = True
            reason = reason or "multiple_count_entities"
    operations = (
        semantics.operations
        if semantics is not None
        else tuple(expr.aggregation for expr in expressions)
    )
    base_grouping = semantics.grouping if semantics is not None else None
    if base_grouping is None:
        for expr in expressions:
            if expr.grouping:
                base_grouping = expr.grouping
                break
    ranking_dimension, rank, rank_direction = _parse_ranking(normalized)
    grouping = _detect_grouping(normalized, base_grouping, ranking_dimension)
    periods, period_kind, relative_period = _parse_period_requirements(
        normalized, grouping
    )
    filters, branch_exclude = _parse_filters(normalized)
    branches = _extract_branches(normalized)
    output_shape = _parse_output_shape(normalized)
    comparison: str | None = None
    comparison_word = bool(
        re.search(
            r"\b(?:compara|comparar|comparacion|contra|versus|vs|frente a|comparando)\b",
            normalized,
        )
    )
    if len(periods) > 1 and (comparison_word or "contra" in normalized):
        comparison = "periods"
    elif len(branches) == 2 and (comparison_word or "entre" in normalized):
        comparison = "branches"
    elif "comparando anos" in normalized or "comparacion de anos" in normalized:
        comparison = "years"
    if branch_exclude and branches:
        comparison = None
    return BusinessQuery(
        raw=question,
        normalized=normalized,
        expressions=tuple(expressions),
        operations=tuple(operations),
        tax_mode=tax_mode,
        tax_conflict=tax_conflict,
        count_entities=tuple(count_entities),
        conflict=conflict,
        reason=reason,
        grouping=grouping,
        branches=branches,
        branch_exclude=branch_exclude,
        periods=periods,
        period_kind=period_kind,
        relative_period=relative_period,
        filters=filters,
        comparison=comparison,
        rank=rank,
        rank_direction=rank_direction,
        output_shape=output_shape,
    )


def semantic_conflict(question: str) -> bool:
    return parse_business_query(question).conflict


def semantic_sql_issues(query: BusinessQuery, sql: str) -> tuple[str, ...]:
    """Verify the SQL AST implements the parsed business calculation."""
    from business_analyzer.ai.sql_semantic_validation import (
        semantic_sql_issues as structural_semantic_sql_issues,
    )

    return cast(tuple[str, ...], structural_semantic_sql_issues(query, sql))


def validate_semantic_sql(question: str, sql: str) -> bool:
    """Return True only when the SQL implements the parsed question."""
    query = parse_business_query(question)
    return not semantic_sql_issues(query, sql)
