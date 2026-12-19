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

SEMANTIC_VERSION = "r28"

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
    grouping = semantics.grouping if semantics is not None else None
    if grouping is None:
        for expr in expressions:
            if expr.grouping:
                grouping = expr.grouping
                break
    branches = _extract_branches(normalized)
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
    )


def semantic_conflict(question: str) -> bool:
    return parse_business_query(question).conflict


def _issue(issues: list[str], condition: bool, message: str) -> None:
    if not condition:
        issues.append(message)


def semantic_sql_issues(query: BusinessQuery, sql: str) -> tuple[str, ...]:
    """Verify that SQL contains evidence for the parsed business calculation."""
    issues: list[str] = []
    if not sql or not sql.strip():
        return ("empty_sql",)
    if query.conflict:
        return ("conflicting_semantics",)
    if len(query.expressions) != 1:
        return ("expression_count_mismatch",)
    expr = query.expressions[0]
    lower = sql.lower()
    collapsed = re.sub(r"\s+", " ", lower)
    metric = expr.metric
    aggregation = expr.aggregation
    tax = expr.tax_mode

    if expr.special == "negative_profit_products":
        _issue(issues, "count(" in collapsed, "count_missing")
        _issue(issues, "group by" in collapsed, "grouping_missing")
        _issue(
            issues,
            "totalsiniva" in lower and "valorcosto" in lower and "< 0" in collapsed,
            "negative_profit_evidence_missing",
        )
        _issue(issues, "articuloscodigo" in lower, "product_key_missing")
        return tuple(issues)
    if expr.special == "negative_lines":
        _issue(issues, "count(" in collapsed, "count_missing")
        _issue(
            issues,
            bool(re.search(r"cantidad\s*<\s*0", collapsed)),
            "negative_quantity_missing",
        )
        return tuple(issues)

    if aggregation == "count" or metric in {
        "documents",
        "invoices",
        "customers",
        "products",
        "lines",
        "brands",
        "categories",
        "subcategories",
        "vendors",
        "suppliers",
    }:
        entity = expr.entity or metric
        _issue(issues, bool(re.search(r"count\s*\(", collapsed)), "count_missing")
        if entity == "sales":
            _issue(
                issues,
                "documentoscodigo" in lower and "numerodocumento" in lower,
                "sales_count_identity_missing",
            )
            _issue(
                issues,
                all(code in lower for code in ("fed", "fef", "fet")),
                "commercial_invoice_filter_missing",
            )
        elif entity == "invoices":
            _issue(
                issues,
                "documentoscodigo" in lower and "numerodocumento" in lower,
                "invoice_identity_missing",
            )
            _issue(
                issues,
                all(code in lower for code in ("fed", "fef", "fet")),
                "commercial_invoice_filter_missing",
            )
        elif entity == "documents":
            _issue(
                issues,
                "documentoscodigo" in lower and "numerodocumento" in lower,
                "document_identity_missing",
            )
        elif entity == "customers":
            _issue(issues, "tercerosid" in lower, "customer_identity_missing")
        elif entity in {
            "brands",
            "categories",
            "subcategories",
            "vendors",
            "suppliers",
        }:
            # Distinct-entity calculations use their own column and DISTINCT.
            column = {
                "brands": "marca",
                "categories": "categoria",
                "subcategories": "subcategoria",
                "vendors": "vendedor",
                "suppliers": "proveedor",
            }[entity]
            _issue(
                issues,
                "distinct" in collapsed and column in lower,
                "distinct_evidence_missing",
            )
        elif entity == "products":
            _issue(
                issues,
                "articuloscodigo" in lower or "distinct" in collapsed,
                "product_evidence_missing",
            )
        elif entity == "lines":
            _issue(issues, "cantidad" in lower, "line_evidence_missing")
        return tuple(issues)

    if metric == "sales":
        expected = "totalmasiva" if tax == "con_iva" else "totalsiniva"
        forbidden = "totalsiniva" if tax == "con_iva" else "totalmasiva"
        _issue(issues, expected in lower, f"sales_column_missing:{expected}")
        _issue(issues, forbidden not in lower, f"wrong_sales_tax_basis:{forbidden}")
    elif metric == "cost":
        _issue(issues, "valorcosto" in lower, "cost_column_missing")
        _issue(issues, "totalmasiva" not in lower, "wrong_cost_tax_basis")
    elif metric == "profit":
        _issue(
            issues,
            "totalsiniva" in lower and "valorcosto" in lower and "-" in collapsed,
            "profit_expression_missing",
        )
        _issue(issues, "totalmasiva" not in lower, "wrong_profit_tax_basis")
    elif metric == "margin":
        _issue(
            issues,
            "totalsiniva" in lower
            and "valorcosto" in lower
            and "/" in collapsed
            and "nullif" in lower,
            "margin_ratio_missing",
        )
        _issue(issues, "totalmasiva" not in lower, "wrong_margin_tax_basis")
    elif metric == "tax":
        _issue(
            issues,
            "totalmasiva" in lower and "totalsiniva" in lower and "-" in collapsed,
            "tax_expression_missing",
        )
    elif metric == "quantity":
        _issue(issues, "cantidad" in lower, "quantity_column_missing")
        _issue(
            issues,
            "sum(" in collapsed or "avg(" in collapsed,
            "quantity_aggregation_missing",
        )
    else:
        # Unknown metric/shape: the deterministic builder already rejected it.
        return tuple(issues)

    if aggregation == "sum":
        _issue(issues, "sum(" in collapsed, "sum_missing")
    elif aggregation == "ticket":
        _issue(issues, "count(distinct" in collapsed, "ticket_denominator_missing")
        _issue(issues, "nullif" in lower, "ticket_zero_guard_missing")
        _issue(issues, "sum(" in collapsed, "ticket_numerator_missing")
    elif aggregation == "daily_average":
        _issue(issues, "avg(" in collapsed, "daily_average_missing")
        _issue(issues, "sum(" in collapsed, "daily_total_missing")
        _issue(issues, "group by" in collapsed, "daily_grouping_missing")
    elif aggregation == "margin_ratio":
        _issue(issues, "/" in collapsed and "nullif" in lower, "margin_ratio_missing")
    elif aggregation == "average":
        _issue(issues, "avg(" in collapsed, "average_missing")
    elif aggregation == "minmax":
        _issue(issues, "min(" in collapsed or "max(" in collapsed, "minmax_missing")

    if expr.grouping == "month" or "cada mes" in query.normalized:
        _issue(
            issues,
            bool(re.search(r"month\s*\(\s*fecha\s*\)", collapsed))
            or "group by" in collapsed,
            "month_grouping_missing",
        )
    for branch in query.branches:
        _issue(issues, branch.lower() in lower, f"branch_missing:{branch}")
    for year in sorted(set(re.findall(r"\b(20\d{2})\b", query.normalized))):
        _issue(issues, year in lower, f"period_year_missing:{year}")
    return tuple(issues)


def validate_semantic_sql(question: str, sql: str) -> bool:
    """Return True when SQL is safe for the parsed question (or unparsed)."""
    query = parse_business_query(question)
    if not query.expressions and not query.conflict:
        return True
    return not semantic_sql_issues(query, sql)
