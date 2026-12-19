"""Structural SQL verification for parsed Spanish BI questions.

This module replaces string/regex evidence checks with a T-SQL AST (sqlglot).
Validation is intentionally fail-closed: the projected calculation, exact date
windows, branch predicates, grouping dimension, filters, and denominators must
all be present in the statement that will execute.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Iterable

import sqlglot
from sqlglot import exp

from business_analyzer.ai.query_semantics import BusinessQuery, MetricExpression

_TSQL_DIALECT = "tsql"
_INVOICE_CODES = frozenset({"FED", "FEF", "FET"})
_BRANCH_CODES = frozenset({"FED", "FEF", "FET"})


def _parse_tree(sql: str) -> Any | None:
    try:
        statements = [s for s in sqlglot.parse(str(sql or ""), read=_TSQL_DIALECT) if s]
    except Exception:
        return None
    if len(statements) != 1:
        return None
    tree = statements[0]
    if not isinstance(tree, exp.Select):
        return None
    return tree


def _paren(node: Any) -> Any:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _unwrap(node: Any) -> Any:
    while True:
        node = _paren(node)
        if isinstance(node, exp.Alias):
            node = node.this
        elif isinstance(node, (exp.Cast, exp.TryCast)):
            node = node.this
        elif isinstance(node, exp.Coalesce):
            node = node.this
        else:
            return node


def _column_name(node: Any) -> str | None:
    node = _unwrap(node)
    if isinstance(node, exp.Column):
        return (node.name or "").lower()
    return None


def _is_column(node: Any, name: str) -> bool:
    return _column_name(node) == name.lower()


def _columns(node: Any) -> set[str]:
    return {(col.name or "").lower() for col in node.find_all(exp.Column) if col.name}


def _contains_column(node: Any, name: str) -> bool:
    return name.lower() in _columns(node)


def _literal_string(node: Any) -> str | None:
    node = _unwrap(node)
    if isinstance(node, exp.Literal) and node.is_string:
        return str(node.this)
    return None


def _literal_number(node: Any) -> float | None:
    node = _unwrap(node)
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return float(node.this)
        except (TypeError, ValueError):
            return None
    if isinstance(node, exp.Neg):
        inner = _literal_number(node.this)
        return -inner if inner is not None else None
    return None


def _is_zero(node: Any) -> bool:
    number = _literal_number(node)
    return number is not None and number == 0


def _literal_date(node: Any) -> date | None:
    text = _literal_string(node)
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _is_fecha_column(node: Any) -> bool:
    return _is_column(node, "fecha")


def _has_fecha_column(node: Any, *, inside_month_or_year: bool = False) -> bool:
    node = _paren(node)
    if isinstance(node, (exp.Month, exp.Year)):
        return any(_is_fecha_column(c) for c in node.find_all(exp.Column))
    if isinstance(node, exp.Column):
        return _is_fecha_column(node)
    return any(_has_fecha_column(child) for child in node.iter_expressions())


def _function_contains_fecha(node: Any, cls: type[Any]) -> bool:
    for found in node.find_all(cls):
        if _contains_column(found, "fecha"):
            return True
    return False


def _has_month_fecha(node: Any) -> bool:
    return _function_contains_fecha(node, exp.Month)


def _has_year_fecha(node: Any) -> bool:
    return _function_contains_fecha(node, exp.Year)


def _has_day_fecha(node: Any) -> bool:
    """True when a Fecha column is used as a day (not only inside MONTH/YEAR)."""
    if isinstance(node, (exp.Month, exp.Year)):
        return False
    if isinstance(node, exp.Column):
        return _is_fecha_column(node)
    return any(_has_day_fecha(child) for child in node.iter_expressions())


def _safe_find_all(node: Any, cls: type[Any]) -> list[Any]:
    try:
        return list(node.find_all(cls))
    except Exception:
        return []


def _selects(tree: Any) -> list[Any]:
    found = [tree] if isinstance(tree, exp.Select) else []
    for select in tree.find_all(exp.Select):
        if select is not tree:
            found.append(select)
    return found


def _projection_items(select: Any) -> list[tuple[str | None, Any]]:
    items: list[tuple[str | None, Any]] = []
    for item in select.expressions or []:
        alias = item.alias if isinstance(item, exp.Alias) else None
        expr = item.this if isinstance(item, exp.Alias) else item
        items.append((alias.lower() if isinstance(alias, str) else alias, expr))
    return items


def _projection_alias_map(select: Any) -> dict[str, Any]:
    mapping: dict[str, Any] = {}
    for alias, expr in _projection_items(select):
        if alias:
            mapping[alias] = expr
    return mapping


def _sql_lower(node_or_sql: Any) -> str:
    if isinstance(node_or_sql, str):
        return node_or_sql.lower()
    try:
        return str(node_or_sql.sql(dialect=_TSQL_DIALECT)).lower()
    except Exception:
        return ""


def _is_metric_payload(node: Any, metric: str, tax: str) -> bool:
    node = _unwrap(node)
    if metric == "sales":
        if tax == "con_iva":
            return _is_column(node, "totalmasiva")
        if tax == "sin_iva":
            return _is_column(node, "totalsiniva")
        return _is_column(node, "totalmasiva") or _is_column(node, "totalsiniva")
    if metric == "cost":
        return _is_column(node, "valorcosto")
    if metric == "profit":
        return (
            isinstance(node, exp.Sub)
            and _is_column(node.this, "totalsiniva")
            and _is_column(node.expression, "valorcosto")
        )
    if metric == "tax":
        return (
            isinstance(node, exp.Sub)
            and _is_column(node.this, "totalmasiva")
            and _is_column(node.expression, "totalsiniva")
        )
    if metric == "quantity":
        return _is_column(node, "cantidad")
    return False


def _case_payload_matches(node: Any, predicate: Any) -> bool:
    node = _unwrap(node)
    if isinstance(node, exp.Case):
        ifs = node.args.get("ifs") or []
        if not ifs:
            return False
        for item in ifs:
            true_node = item.args.get("true")
            if true_node is None or not _case_payload_matches(true_node, predicate):
                return False
        else_node = node.args.get("else")
        if else_node is not None and not _is_zero(else_node):
            return False
        return True
    if isinstance(node, exp.If):
        true_node = node.args.get("true")
        return true_node is not None and _case_payload_matches(true_node, predicate)
    return bool(predicate(node))


def _payload_matches(node: Any, predicate: Any) -> bool:
    return _case_payload_matches(node, predicate)


def _derived_aliases(tree: Any, top: Any) -> dict[str, Any]:
    aliases: dict[str, Any] = {}
    for select in _selects(tree):
        if select is top:
            continue
        for alias, expr in _projection_items(select):
            if alias:
                aliases.setdefault(alias, expr)
    return aliases


def _sum_matches(
    expr: Any,
    metric: str,
    tax: str,
    aliases: dict[str, Any] | None = None,
    depth: int = 0,
) -> bool:
    node = _unwrap(expr)
    if not isinstance(node, exp.Sum):
        return False
    if _payload_matches(
        node.this, lambda inner: _is_metric_payload(inner, metric, tax)
    ):
        return True
    payload = _unwrap(node.this)
    if aliases and depth < 4 and isinstance(payload, exp.Column):
        derived = aliases.get((payload.name or "").lower())
        if derived is not None:
            if isinstance(_unwrap(derived), exp.Sum):
                return _sum_matches(derived, metric, tax, aliases, depth + 1)
            return _payload_matches(
                derived, lambda inner: _is_metric_payload(inner, metric, tax)
            )
    return False


def _avg_matches(expr: Any, metric: str, tax: str) -> bool:
    node = _unwrap(expr)
    if not isinstance(node, exp.Avg):
        return False
    return _payload_matches(
        node.this, lambda inner: _is_metric_payload(inner, metric, tax)
    )


def _count_node(expr: Any) -> Any | None:
    node = _unwrap(expr)
    if isinstance(node, exp.Count):
        return node
    return node.find(exp.Count) if isinstance(node, exp.Expression) else None


def _count_distinct(expr: Any) -> bool:
    node = _unwrap(expr)
    return isinstance(node, exp.Count) and isinstance(node.this, exp.Distinct)


def _has_concat(node: Any) -> bool:
    if _safe_find_all(node, exp.Concat):
        return True
    concat = getattr(exp, "ConcatWs", None)
    if concat is not None and _safe_find_all(node, concat):
        return True
    return "concat(" in _sql_lower(node)


def _document_identity(node: Any) -> bool:
    cols = _columns(node)
    return {"documentoscodigo", "numerodocumento"}.issubset(cols) and _has_concat(node)


def _count_metric_matches(expr: Any, expression: MetricExpression) -> bool:
    node = _unwrap(expr)
    if not isinstance(node, exp.Count):
        return False
    metric = expression.metric
    entity = expression.entity or metric
    if metric == "documents" or entity == "documents":
        return isinstance(node.this, exp.Distinct) and _document_identity(node.this)
    if entity in {"sales", "invoices"}:
        return isinstance(node.this, exp.Distinct) and _document_identity(node.this)
    if metric == "customers" or entity == "customers":
        return _count_distinct(expr) and _contains_column(node, "tercerosid")
    if metric == "products" or entity == "products":
        return _count_distinct(expr) and (
            _contains_column(node, "articuloscodigo")
            or _contains_column(node, "articulosnombre")
        )
    if metric == "brands" or entity == "brands":
        return _count_distinct(expr) and _contains_column(node, "marca")
    if metric == "categories" or entity == "categories":
        return _count_distinct(expr) and _contains_column(node, "categoria")
    if metric == "subcategories" or entity == "subcategories":
        return _count_distinct(expr) and _contains_column(node, "subcategoria")
    if metric == "vendors" or entity == "vendors":
        return _count_distinct(expr) and any(
            "vendedor" in name for name in _columns(node)
        )
    if metric == "suppliers" or entity == "suppliers":
        return _count_distinct(expr) and _contains_column(node, "proveedor")
    if metric == "lines" or entity == "lines":
        return isinstance(node.this, exp.Star) or bool(node.this is not None)
    return False


def _ratio_denominator_matches_identity(node: Any) -> bool:
    node = _unwrap(node)
    if not isinstance(node, exp.Nullif):
        return False
    inner = _unwrap(node.this)
    if not isinstance(inner, exp.Count) or not isinstance(inner.this, exp.Distinct):
        return False
    return _document_identity(inner.this)


def _ratio_denominator_matches_sales(node: Any, tax: str) -> bool:
    node = _unwrap(node)
    if not isinstance(node, exp.Nullif):
        return False
    inner = _unwrap(node.this)
    if not isinstance(inner, exp.Sum):
        return False
    return _payload_matches(
        inner.this,
        lambda value: _is_column(value, "totalsiniva")
        or (tax == "con_iva" and _is_column(value, "totalmasiva")),
    )


def _ticket_matches(expr: Any, expression: MetricExpression) -> bool:
    node = _unwrap(expr)
    if not isinstance(node, exp.Div):
        return False
    metric = expression.metric
    tax = expression.tax_mode
    return _sum_matches(node.this, metric, tax) and _ratio_denominator_matches_identity(
        node.expression
    )


def _margin_matches(expr: Any) -> bool:
    node = _unwrap(expr)
    if not isinstance(node, exp.Div):
        return False
    return _sum_matches(
        node.this, "profit", "none"
    ) and _ratio_denominator_matches_sales(node.expression, "sin_iva")


def _daily_average_matches(
    tree: Any, select: Any, expression: MetricExpression
) -> bool:
    value_exprs = [expr for _, expr in _projection_items(select)]
    if not any(isinstance(_unwrap(expr), exp.Avg) for expr in value_exprs):
        return False
    # Inner query must aggregate the metric per day (Fecha) and outer average those.
    for inner in _selects(tree):
        if inner is select:
            continue
        group = inner.args.get("group")
        if not group:
            continue
        group_exprs = list(group.expressions or [])
        if not any(_has_day_fecha(expr) for expr in group_exprs):
            continue
        if any(
            _sum_matches(item, expression.metric, expression.tax_mode)
            for _, item in _projection_items(inner)
        ):
            return True
    return False


def _value_projection_satisfies(
    query: BusinessQuery,
    tree: Any,
    select: Any,
    expr: MetricExpression,
    expr_ast: Any,
) -> bool:
    metric = expr.metric
    aggregation = expr.aggregation
    tax = expr.tax_mode
    aliases = _derived_aliases(tree, select)
    if expr.special == "negative_profit_products":
        return _negative_profit_products_matches(tree, select)
    if expr.special == "negative_lines":
        return _count_metric_matches(expr_ast, expr)
    if aggregation == "ticket":
        return _ticket_matches(expr_ast, expr)
    if aggregation == "margin_ratio" or metric == "margin":
        return _margin_matches(expr_ast)
    if aggregation == "daily_average":
        return _daily_average_matches(tree, select, expr)
    if aggregation == "count":
        return _count_metric_matches(expr_ast, expr)
    if aggregation == "average":
        return _avg_matches(expr_ast, metric, tax)
    if aggregation == "minmax":
        node = _unwrap(expr_ast)
        if isinstance(node, (exp.Min, exp.Max)):
            return _payload_matches(
                node.this, lambda value: _is_metric_payload(value, metric, tax)
            )
        return False
    if metric in {
        "documents",
        "invoices",
        "customers",
        "products",
        "brands",
        "categories",
        "subcategories",
        "vendors",
        "suppliers",
        "lines",
    }:
        return _count_metric_matches(expr_ast, expr)
    return _sum_matches(expr_ast, metric, tax, aliases)


# ---------------------------------------------------------------------------
# Period and date extraction


Interval = tuple[date | None, date | None]


def _intersect_interval(a: Interval, b: Interval) -> Interval | None:
    start_a, end_a = a
    start_b, end_b = b
    start = (
        start_a
        if start_b is None
        else start_b
        if start_a is None
        else max(start_a, start_b)
    )
    end = end_a if end_b is None else end_b if end_a is None else min(end_a, end_b)
    if start is not None and end is not None and start >= end:
        return None
    return (start, end)


def _date_leaf_interval(node: Any) -> Interval | None:
    node = _paren(node)
    if isinstance(node, (exp.GTE, exp.GT, exp.LTE, exp.LT, exp.EQ)):
        left = _unwrap(node.this)
        right = _unwrap(node.expression)
        if _is_fecha_column(left):
            value = _literal_date(right)
            if value is None:
                return None
            if isinstance(node, exp.GTE):
                return (value, None)
            if isinstance(node, exp.GT):
                return (value + timedelta(days=1), None)
            if isinstance(node, exp.LTE):
                return (None, value + timedelta(days=1))
            if isinstance(node, exp.LT):
                return (None, value)
            if isinstance(node, exp.EQ):
                return (value, value + timedelta(days=1))
        if _is_fecha_column(right):
            value = _literal_date(left)
            if value is None:
                return None
            if isinstance(node, exp.GTE):
                return (None, value + timedelta(days=1))
            if isinstance(node, exp.GT):
                return (None, value)
            if isinstance(node, exp.LTE):
                return (value, None)
            if isinstance(node, exp.LT):
                return (value + timedelta(days=1), None)
            if isinstance(node, exp.EQ):
                return (value, value + timedelta(days=1))
        return None
    if isinstance(node, exp.Between):
        target = _unwrap(node.this)
        if _is_fecha_column(target):
            low = _literal_date(node.args.get("low"))
            high = _literal_date(node.args.get("high"))
            if low is not None and high is not None:
                return (low, high + timedelta(days=1))
    return None


def _date_intervals(expr: Any) -> list[Interval] | None:
    expr = _paren(expr)
    if isinstance(expr, exp.And):
        left = _date_intervals(expr.this)
        right = _date_intervals(expr.expression)
        if left is None:
            return right
        if right is None:
            return left
        combined: list[Interval] = []
        for a in left:
            for b in right:
                inter = _intersect_interval(a, b)
                if inter is not None and inter not in combined:
                    combined.append(inter)
        return combined
    if isinstance(expr, exp.Or):
        left = _date_intervals(expr.this)
        right = _date_intervals(expr.expression)
        if left is None or right is None:
            return None
        combined = list(left)
        for item in right:
            if item not in combined:
                combined.append(item)
        return combined
    leaf = _date_leaf_interval(expr)
    if leaf is not None:
        return [leaf]
    return None


def _finite_windows(intervals: Iterable[Interval]) -> tuple[set[tuple[str, str]], bool]:
    windows: set[tuple[str, str]] = set()
    unbounded = False
    for start, end in intervals:
        if start is None or end is None:
            unbounded = True
            continue
        windows.add((start.isoformat(), end.isoformat()))
    return windows, unbounded


def _date_part_windows(where_expr: Any) -> set[tuple[str, str]]:
    years: set[int] = set()
    months: set[int] = set()
    for node in where_expr.find_all(exp.EQ):
        left, right = _unwrap(node.this), _unwrap(node.expression)
        for part, other in ((left, right), (right, left)):
            value = _literal_number(other)
            if value is None or int(value) != value:
                continue
            if isinstance(part, exp.Year) and _contains_column(part, "fecha"):
                years.add(int(value))
            elif isinstance(part, exp.Month) and _contains_column(part, "fecha"):
                months.add(int(value))
    windows: set[tuple[str, str]] = set()
    if years and months:
        for year in years:
            for month in months:
                if 1 <= month <= 12:
                    start = date(year, month, 1)
                    end = (
                        date(year + 1, 1, 1)
                        if month == 12
                        else date(year, month + 1, 1)
                    )
                    windows.add((start.isoformat(), end.isoformat()))
    elif years:
        for year in years:
            windows.add(
                (date(year, 1, 1).isoformat(), date(year + 1, 1, 1).isoformat())
            )
    return windows


def _collect_where_windows(tree: Any) -> tuple[set[tuple[str, str]], bool]:
    windows: set[tuple[str, str]] = set()
    unbounded = False
    for select in _selects(tree):
        where = select.args.get("where")
        if not where:
            continue
        intervals = _date_intervals(where.this)
        if intervals is not None:
            found, is_unbounded = _finite_windows(intervals)
            windows.update(found)
            unbounded = unbounded or is_unbounded
        part_windows = _date_part_windows(where.this)
        if part_windows:
            windows.update(part_windows)
    return windows, unbounded


def _projection_date_windows(expr: Any) -> set[tuple[str, str]]:
    windows: set[tuple[str, str]] = set()
    for if_node in _safe_find_all(expr, exp.If):
        condition = if_node.this
        intervals = _date_intervals(condition)
        if intervals is not None:
            found, _ = _finite_windows(intervals)
            windows.update(found)
    return windows


def _collect_projection_windows(expr: Any) -> tuple[set[tuple[str, str]], bool]:
    windows: set[tuple[str, str]] = set()
    for if_node in _safe_find_all(expr, exp.If):
        intervals = _date_intervals(if_node.this)
        if intervals is not None:
            found, unbounded = _finite_windows(intervals)
            windows.update(found)
            if unbounded:
                return windows, True
    return windows, False


def _period_issues(query: BusinessQuery, tree: Any) -> list[str]:
    issues: list[str] = []
    if query.period_kind == "windows" and query.periods:
        expected = set(query.periods)
        where_windows, unbounded = _collect_where_windows(tree)
        if unbounded:
            issues.append("period_unbounded")
        if where_windows != expected:
            issues.append(
                "period_windows_mismatch:"
                + ",".join(f"{start}..{end}" for start, end in sorted(expected))
            )
        if query.comparison == "periods":
            top = tree if isinstance(tree, exp.Select) else None
            if top is None:
                return issues + ["query_shape_invalid"]
            for alias, expr in _projection_items(top):
                if alias in {"valor_a", "valor_b"}:
                    proj_windows, proj_unbounded = _collect_projection_windows(expr)
                    if (
                        proj_unbounded
                        or len(proj_windows) != 1
                        or not proj_windows.issubset(expected)
                    ):
                        issues.append(f"comparison_period_missing:{alias}")
    elif query.period_kind == "relative" and query.relative_period:
        sql_lower = _sql_lower(tree)
        rel = query.relative_period
        if rel.startswith("last_") and rel.endswith("_days"):
            digits = re.search(r"\d+", rel)
            if digits:
                days = digits.group(0)
                if not re.search(
                    rf"dateadd\s*\(\s*day\s*,\s*-{days}\s*,\s*(?:getdate|current_timestamp)",
                    sql_lower,
                ):
                    issues.append(f"relative_period_mismatch:{rel}")
        elif rel == "current_year":
            if not re.search(
                r"year\s*\(\s*fecha\s*\)\s*=\s*year\s*\(\s*(?:getdate|current_timestamp)",
                sql_lower,
            ):
                issues.append(f"relative_period_mismatch:{rel}")
        elif rel == "current_month":
            if not (
                re.search(
                    r"year\s*\(\s*fecha\s*\)\s*=\s*year\s*\(\s*(?:getdate|current_timestamp)",
                    sql_lower,
                )
                and re.search(
                    r"month\s*\(\s*fecha\s*\)\s*=\s*month\s*\(\s*(?:getdate|current_timestamp)",
                    sql_lower,
                )
            ):
                issues.append(f"relative_period_mismatch:{rel}")
        elif rel == "previous_month":
            if not re.search(r"dateadd\s*\(\s*month\s*,\s*-1\s*,", sql_lower):
                issues.append(f"relative_period_mismatch:{rel}")
    return issues


# ---------------------------------------------------------------------------
# Branch and WHERE filters


@dataclass
class BranchPredicates:
    positive_eq: set[str] = field(default_factory=set)
    negative_eq: set[str] = field(default_factory=set)
    positive_in: list[frozenset[str]] = field(default_factory=list)
    negative_in: list[frozenset[str]] = field(default_factory=list)
    all_leaves: list[Any] = field(default_factory=list)


def _walk_branch_expr(
    node: Any,
    preds: BranchPredicates,
    negated: bool = False,
    under_or: bool = False,
) -> None:
    node = _paren(node)
    if isinstance(node, exp.Not):
        _walk_branch_expr(node.this, preds, not negated, under_or)
        return
    if isinstance(node, exp.And):
        _walk_branch_expr(node.this, preds, negated, under_or)
        _walk_branch_expr(node.expression, preds, negated, under_or)
        return
    if isinstance(node, exp.Or):
        _walk_branch_expr(node.this, preds, negated, True)
        _walk_branch_expr(node.expression, preds, negated, True)
        return
    if under_or:
        return
    if isinstance(node, exp.EQ):
        left, right = _unwrap(node.this), _unwrap(node.expression)
        if _is_column(left, "documentoscodigo"):
            value = _literal_string(right)
            if value and value.upper() in _BRANCH_CODES:
                (preds.negative_eq if negated else preds.positive_eq).add(value.upper())
        elif _is_column(right, "documentoscodigo"):
            value = _literal_string(left)
            if value and value.upper() in _BRANCH_CODES:
                (preds.negative_eq if negated else preds.positive_eq).add(value.upper())
    elif isinstance(node, exp.NEQ):
        left, right = _unwrap(node.this), _unwrap(node.expression)
        value = None
        if _is_column(left, "documentoscodigo"):
            value = _literal_string(right)
        elif _is_column(right, "documentoscodigo"):
            value = _literal_string(left)
        if value and value.upper() in _BRANCH_CODES:
            preds.negative_eq.add(value.upper())
    elif isinstance(node, exp.In):
        target = _unwrap(node.this)
        if _is_column(target, "documentoscodigo"):
            values = {
                str(item.this).upper()
                for item in (node.expressions or [])
                if isinstance(_unwrap(item), exp.Literal) and _unwrap(item).is_string
            }
            if values and values.issubset(_BRANCH_CODES):
                (preds.negative_in if negated else preds.positive_in).append(
                    frozenset(values)
                )


def _collect_branch_predicates(tree: Any) -> BranchPredicates:
    preds = BranchPredicates()
    for select in _selects(tree):
        where = select.args.get("where")
        if where:
            _walk_branch_expr(where.this, preds)
            preds.all_leaves.extend(where.find_all((exp.EQ, exp.NEQ, exp.In)))
    return preds


def _branch_case_values(expr: Any) -> tuple[set[str], set[str]]:
    positive: set[str] = set()
    negative: set[str] = set()
    for if_node in _safe_find_all(expr, exp.If):
        preds = BranchPredicates()
        _walk_branch_expr(if_node.this, preds)
        positive.update(preds.positive_eq)
        negative.update(preds.negative_eq)
    return positive, negative


def _branch_issues(query: BusinessQuery, tree: Any) -> list[str]:
    issues: list[str] = []
    preds = _collect_branch_predicates(tree)
    expected = set(query.branches)
    if query.comparison == "branches" and len(expected) == 2:
        top = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
        if top is None:
            return ["query_shape_invalid"]
        seen_cases: set[str] = set()
        negative_cases: set[str] = set()
        for _, expr in _projection_items(top):
            pos, neg = _branch_case_values(expr)
            seen_cases.update(pos)
            negative_cases.update(neg)
        if not expected.issubset(seen_cases) or negative_cases.intersection(expected):
            issues.append("branch_comparison_cases_missing")
        if preds.negative_eq.intersection(expected) or any(
            expected.intersection(values) for values in preds.negative_in
        ):
            issues.append("branch_exclusion_operator")
        return issues

    if query.output_shape == "branch_set":
        if not expected.issubset(
            set().union(*preds.positive_in) if preds.positive_in else set()
        ):
            issues.append("branch_set_filter_missing")
        if preds.negative_eq.intersection(expected):
            issues.append("branch_exclusion_operator")
        return issues

    if query.grouping == "branch":
        if expected:
            matched_in = any(set(values) == expected for values in preds.positive_in)
            matched_eq = preds.positive_eq == expected
            if not (matched_in or matched_eq):
                issues.append("branch_group_filter_missing")
            if preds.negative_eq.intersection(expected) or any(
                expected.intersection(values) for values in preds.negative_in
            ):
                issues.append("branch_exclusion_operator")
        return issues

    if query.branch_exclude and expected:
        for code in expected:
            matched_neg = code in preds.negative_eq or any(
                code in values for values in preds.negative_in
            )
            if not matched_neg or code in preds.positive_eq:
                issues.append(f"branch_exclusion_missing:{code}")
        return issues

    if len(expected) == 1:
        code = next(iter(expected))
        if code not in preds.positive_eq and not any(
            values == frozenset({code}) for values in preds.positive_in
        ):
            issues.append(f"branch_filter_missing:{code}")
        if code in preds.negative_eq or any(
            code in values for values in preds.negative_in
        ):
            issues.append(f"branch_exclusion_operator:{code}")
        return issues

    # Company-wide query: reject injected branch-specific exclusions/filters.
    if preds.positive_eq or preds.negative_eq:
        issues.append("unexpected_branch_filter")
    for values in preds.negative_in:
        if values.intersection(_BRANCH_CODES):
            issues.append("unexpected_branch_exclusion")
    for values in preds.positive_in:
        if values.intersection(_BRANCH_CODES) and values != _INVOICE_CODES:
            issues.append("unexpected_branch_filter")
    return issues


def _has_quantity_sign(tree: Any, sign: str) -> bool:
    expected_op = {
        "negative": (exp.LT, -1),
        "positive": (exp.GT, 1),
        "nonnegative": (exp.GTE, 0),
    }.get(sign)
    if expected_op is None:
        return False
    op_cls, direction = expected_op
    for node in tree.find_all(op_cls):
        left, right = _unwrap(node.this), _unwrap(node.expression)
        if _is_column(left, "cantidad"):
            number = _literal_number(right)
            if number is None:
                continue
            if sign == "negative" and number == 0:
                return True
            if sign == "positive" and number == 0:
                return True
            if sign == "nonnegative" and number == 0:
                return True
        if _is_column(right, "cantidad"):
            number = _literal_number(left)
            if number is not None and number == 0:
                return True
    return False


def _category_filter_states(tree: Any) -> set[str]:
    states: set[str] = set()
    for node in tree.find_all(exp.Is):
        right = _unwrap(node.expression) if node.expression is not None else None
        if not isinstance(right, exp.Null):
            continue
        if not _contains_column(node.this, "categoria"):
            continue
        negated = isinstance(node.parent, exp.Not)
        states.add("present" if negated else "missing")
    return states


def _negative_comparison_text_filters(
    node: Any, left_cols: set[str], right_cols: set[str]
) -> set[str]:
    found: set[str] = set()
    targets = left_cols | right_cols
    for node_cmp in node.find_all(exp.NEQ):
        left = node_cmp.this
        right = node_cmp.args.get("expression")
        for candidate, other in ((left, right), (right, left)):
            if candidate is None or other is None:
                continue
            if not _columns(candidate).intersection(targets):
                continue
            text = _literal_string(other)
            if text:
                found.add(text.strip("%").upper())
    for node_cmp in node.find_all(exp.In):
        if not isinstance(node_cmp.parent, exp.Not):
            continue
        target = node_cmp.this
        if not _columns(target).intersection(targets):
            continue
        for item in node_cmp.expressions or []:
            text = _literal_string(item)
            if text:
                found.add(text.strip("%").upper())
    return found


def _comparison_text_filters(
    node: Any, left_cols: set[str], right_cols: set[str]
) -> set[str]:
    found: set[str] = set()
    targets = left_cols | right_cols
    for cmp_cls in (exp.EQ, exp.Like, exp.ILike):
        for node_cmp in node.find_all(cmp_cls):
            left = node_cmp.this
            right = node_cmp.args.get("expression")
            for candidate, other in ((left, right), (right, left)):
                if candidate is None or other is None:
                    continue
                if not _columns(candidate).intersection(targets):
                    continue
                text = _literal_string(other)
                if text:
                    found.add(text.strip("%").upper())
    for node_cmp in node.find_all(exp.In):
        target = node_cmp.this
        if not _columns(target).intersection(targets):
            continue
        for item in node_cmp.expressions or []:
            text = _literal_string(item)
            if text:
                found.add(text.strip("%").upper())
    return found


def _filter_issues(query: BusinessQuery, tree: Any) -> list[str]:
    issues: list[str] = []
    for kind, value in query.filters:
        if kind == "brand":
            values = _comparison_text_filters(tree, {"marca"}, set())
            if value.upper() not in values:
                issues.append(f"brand_filter_missing:{value}")
        elif kind == "brand_excluded":
            values = _negative_comparison_text_filters(tree, {"marca"}, set())
            if value.upper() not in values:
                issues.append(f"brand_filter_missing:{value}")
        elif kind == "supplier":
            values = _comparison_text_filters(tree, {"proveedor"}, set())
            if value.upper() not in values:
                issues.append(f"supplier_filter_missing:{value}")
        elif kind == "supplier_excluded":
            values = _negative_comparison_text_filters(tree, {"proveedor"}, set())
            if value.upper() not in values:
                issues.append(f"supplier_filter_missing:{value}")
        elif kind == "customer":
            values = _comparison_text_filters(
                tree, {"tercerosnombres", "tercerosnombres"}, {"cliente"}
            )
            if value.upper() not in values and not re.search(
                rf"\b{re.escape(value.lower())}\b", _sql_lower(tree)
            ):
                issues.append(f"customer_filter_missing:{value}")
        elif kind == "category":
            states = _category_filter_states(tree)
            if value not in states:
                issues.append(f"category_filter_missing:{value}")
        elif kind == "quantity":
            if not _has_quantity_sign(tree, value):
                issues.append(f"quantity_filter_missing:{value}")
        elif kind == "weekday":
            lower = _sql_lower(tree)
            day_es = {
                "monday": "lunes",
                "tuesday": "martes",
                "wednesday": "miercoles",
                "thursday": "jueves",
                "friday": "viernes",
                "saturday": "sabado",
                "sunday": "domingo",
            }.get(value, value)
            has_weekday_fn = any(
                token in lower
                for token in (
                    "weekday",
                    "dayofweek",
                    "datepart",
                    "datename",
                    "@@datefirst",
                )
            )
            if not (has_weekday_fn and day_es in lower):
                issues.append(f"weekday_filter_missing:{value}")
    # Invoice count must use the commercial document set, not all documents.
    expressions = query.expressions
    if len(expressions) == 1 and expressions[0].aggregation == "count":
        entity = expressions[0].entity or expressions[0].metric
        if entity in {"sales", "invoices"}:
            preds = _collect_branch_predicates(tree)
            commercial = any(values == _INVOICE_CODES for values in preds.positive_in)
            if not commercial:
                issues.append("commercial_invoice_filter_missing")
    return issues


# ---------------------------------------------------------------------------
# Grouping, ranking, comparison shapes


def _group_expression(node: Any, alias_map: dict[str, Any]) -> Any:
    node = _unwrap(node)
    if isinstance(node, exp.Column) and not node.table:
        alias = (node.name or "").lower()
        if alias in alias_map:
            return alias_map[alias]
    return node


def _group_matches_dimension(
    group_expr: Any,
    dimension: str,
    alias_map: dict[str, Any],
    tree: Any,
) -> bool:
    expr = _group_expression(group_expr, alias_map)
    sql_rendered = _sql_lower(expr)
    if dimension == "month":
        return _has_month_fecha(expr) or (
            isinstance(expr, exp.Column)
            and (expr.name or "").lower() == "mes"
            and _has_month_fecha(tree)
        )
    if dimension == "branch":
        return _contains_column(expr, "documentoscodigo")
    if dimension == "category":
        return _contains_column(expr, "categoria")
    if dimension == "brand":
        return any("marca" in name or "proveedor" in name for name in _columns(expr))
    if dimension == "product":
        return _contains_column(expr, "articuloscodigo") or _contains_column(
            expr, "articulosnombre"
        )
    if dimension == "supplier":
        return _contains_column(expr, "proveedor")
    if dimension == "vendor":
        return (
            any("vendedor" in name for name in _columns(expr))
            or "vendedor" in sql_rendered
        )
    if dimension == "customer":
        return (
            _contains_column(expr, "tercerosid")
            or _contains_column(expr, "tercerosnombres")
            or (isinstance(expr, exp.Column) and (expr.name or "").lower() == "cliente")
        )
    if dimension == "day":
        return _has_day_fecha(expr)
    if dimension == "document_type":
        return _contains_column(expr, "documentoscodigo")
    if dimension == "warehouse":
        return _contains_column(expr, "almacencodigo") or (
            isinstance(expr, exp.Column) and "almacen" in (expr.name or "").lower()
        )
    if dimension == "credit_type":
        return _contains_column(expr, "diascredito")
    if dimension == "weekday":
        return (
            any(
                token in sql_rendered
                for token in ("weekday", "dayofweek", "datepart", "datename")
            )
            or "lunes" in sql_rendered
            or (
                isinstance(expr, exp.Column)
                and any(
                    token in (expr.name or "").lower()
                    for token in ("dia_semana", "dia_orden", "diasemana")
                )
            )
        )
    return False


def _grouping_issues(query: BusinessQuery, tree: Any) -> list[str]:
    issues: list[str] = []
    top = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if top is None:
        return ["query_shape_invalid"]
    group = top.args.get("group")
    dimension = query.grouping
    if dimension is None:
        if group and group.expressions:
            issues.append("unexpected_grouping")
        return issues
    if not group or not group.expressions:
        issues.append(f"grouping_missing:{dimension}")
        return issues
    alias_map = _projection_alias_map(top)
    matching_group = [
        expr
        for expr in group.expressions
        if _group_matches_dimension(expr, dimension, alias_map, tree)
    ]
    if not matching_group:
        issues.append(f"grouping_dimension_mismatch:{dimension}")
    # The grouped dimension must also be projected (key column + value column).
    items = _projection_items(top)
    if items and not any(
        _group_matches_dimension(expr, dimension, alias_map, tree)
        for alias, expr in items
        if alias not in {"valor", "valor_a", "valor_b"}
    ):
        issues.append(f"grouping_key_missing:{dimension}")
    return issues


def _ranking_issues(query: BusinessQuery, tree: Any) -> list[str]:
    if not query.rank_direction:
        return []
    issues: list[str] = []
    top = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if top is None:
        return ["query_shape_invalid"]
    order = top.args.get("order")
    if not order or not order.expressions:
        issues.append("ranking_order_missing")
    else:
        first = order.expressions[0]
        if isinstance(first, exp.Ordered):
            desc = bool(first.args.get("desc"))
            if query.rank_direction == "desc" and not desc:
                issues.append("ranking_direction_mismatch")
            if query.rank_direction == "asc" and desc:
                issues.append("ranking_direction_mismatch")
    if query.rank is not None:
        limit = top.args.get("limit")
        limit_value: int | None = None
        if isinstance(limit, exp.Limit):
            number = _literal_number(limit.expression)
            if number is not None and int(number) == number:
                limit_value = int(number)
        if limit_value != query.rank:
            issues.append(f"ranking_limit_mismatch:{query.rank}")
    return issues


def _negative_profit_products_matches(tree: Any, top: Any) -> bool:
    value_items = _projection_items(top)
    if not any(isinstance(_unwrap(expr), exp.Count) for _, expr in value_items):
        return False
    for inner in _selects(tree):
        if inner is top:
            continue
        group = inner.args.get("group")
        if not group or not any(
            _contains_column(expr, "articuloscodigo")
            or _contains_column(expr, "articulosnombre")
            for expr in (group.expressions or [])
        ):
            continue
        having = inner.args.get("having")
        if not having:
            continue
        has_negative_profit = False
        for lt in _safe_find_all(having, exp.LT):
            number = _literal_number(lt.expression)
            if number != 0:
                continue
            for sum_node in _safe_find_all(lt.this, exp.Sum):
                if _payload_matches(
                    sum_node.this,
                    lambda value: _is_metric_payload(value, "profit", "none"),
                ):
                    has_negative_profit = True
                    break
        if has_negative_profit:
            return True
    return False


def _frequent_customers_matches(tree: Any, top: Any) -> bool:
    value_items = _projection_items(top)
    if not any(isinstance(_unwrap(expr), exp.Count) for _, expr in value_items):
        return False
    for inner in _selects(tree):
        if inner is top:
            continue
        group = inner.args.get("group")
        if not group or not any(
            _contains_column(expr, "tercerosid") for expr in (group.expressions or [])
        ):
            continue
        having = inner.args.get("having")
        if not having:
            continue
        for gte in _safe_find_all(having, exp.GTE):
            threshold = _literal_number(gte.expression)
            if threshold is None or threshold < 2:
                continue
            for count_node in _safe_find_all(gte.this, exp.Count):
                if _count_distinct(count_node) and _document_identity(count_node):
                    return True
    return False


def _anonymous_customers_matches(tree: Any, top: Any) -> bool:
    if not top.args.get("distinct"):
        return False
    if top.args.get("group"):
        return False
    for _, expr in _projection_items(top):
        if _contains_column(expr, "tercerosid") and "hashbytes" in _sql_lower(expr):
            return True
    return False


def _branch_set_matches(query: BusinessQuery, top: Any) -> bool:
    if not top.args.get("distinct") or top.args.get("group"):
        return False
    for _, expr in _projection_items(top):
        if _contains_column(expr, "documentoscodigo"):
            return True
    return False


def _comparison_period_projections_match(
    query: BusinessQuery, top: Any, expression: MetricExpression
) -> list[str]:
    issues: list[str] = []
    expected = set(query.periods)
    items = [(alias, expr) for alias, expr in _projection_items(top)]
    if not any(alias in {"valor_a", "valor_b"} for alias, _ in items):
        return ["comparison_projection_missing"]
    for alias in ("valor_a", "valor_b"):
        matches = [(a, e) for a, e in items if a == alias]
        if not matches:
            issues.append(f"comparison_projection_missing:{alias}")
            continue
        expr = matches[0][1]
        windows, unbounded = _collect_projection_windows(expr)
        if unbounded or len(windows) != 1 or not windows.issubset(expected):
            issues.append(f"comparison_period_missing:{alias}")
        if not _value_projection_satisfies(query, top, top, expression, expr):
            issues.append(f"comparison_calculation_mismatch:{alias}")
    return issues


def _comparison_branch_projections_match(
    query: BusinessQuery, top: Any, expression: MetricExpression
) -> list[str]:
    issues: list[str] = []
    expected = set(query.branches)
    items = _projection_items(top)
    value_items = [
        (alias, expr)
        for alias, expr in items
        if alias in {"valor_a", "valor_b"} or _contains_column(expr, "documentoscodigo")
    ]
    if len(value_items) < 2:
        return ["comparison_projection_missing"]
    seen: set[str] = set()
    for alias, expr in value_items:
        pos, neg = _branch_case_values(expr)
        if neg:
            issues.append("branch_exclusion_operator")
        seen.update(pos)
        if not _value_projection_satisfies(query, top, top, expression, expr):
            issues.append(f"comparison_calculation_mismatch:{alias or 'value'}")
    if not expected.issubset(seen):
        issues.append("branch_comparison_cases_missing")
    return issues


def _j3system_shape_matches(query: BusinessQuery, tree: Any, top: Any) -> bool:
    lower = _sql_lower(tree)
    if "invventas" not in lower or "invventasdetalle" not in lower:
        return False
    if query.output_shape == "j3system_rows":
        return top.args.get("group") is None and any(
            _contains_column(expr, "ventaid") or _contains_column(expr, "almacencodigo")
            for _, expr in _projection_items(top)
        )
    if query.output_shape == "j3system_warehouse_summary":
        for _, expr in _projection_items(top):
            for count_node in _safe_find_all(expr, exp.Count):
                if _count_distinct(count_node) and _contains_column(
                    count_node, "ventaid"
                ):
                    return True
        return False
    return False


def _metric_projection_issues(
    query: BusinessQuery, tree: Any, expression: MetricExpression
) -> list[str]:
    issues: list[str] = []
    top = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if top is None:
        return ["query_shape_invalid"]
    if query.output_shape in {"j3system_rows", "j3system_warehouse_summary"}:
        return (
            []
            if _j3system_shape_matches(query, tree, top)
            else ["j3system_shape_mismatch"]
        )
    if query.output_shape == "branch_set":
        return (
            []
            if _branch_set_matches(query, top)
            else ["branch_set_projection_mismatch"]
        )
    if query.output_shape == "anonymous_customers":
        return (
            []
            if _anonymous_customers_matches(tree, top)
            else ["anonymous_customer_set_mismatch"]
        )
    if query.output_shape == "frequent_customers":
        return (
            []
            if _frequent_customers_matches(tree, top)
            else ["frequent_customer_calculation_mismatch"]
        )
    if expression.special == "negative_profit_products":
        return (
            []
            if _negative_profit_products_matches(tree, top)
            else ["negative_profit_calculation_mismatch"]
        )
    if expression.special == "negative_lines":
        return (
            []
            if _count_metric_matches(_first_value_expr(top), expression)
            else ["negative_line_calculation_mismatch"]
        )

    if query.comparison == "periods":
        issues.extend(_comparison_period_projections_match(query, top, expression))
        return issues
    if query.comparison == "branches":
        issues.extend(_comparison_branch_projections_match(query, top, expression))
        return issues

    items = _projection_items(top)
    if not items:
        return ["projection_missing"]
    valor_items = [(a, e) for a, e in items if a == "valor"]
    if valor_items:
        candidate_exprs = [expr_ast for _, expr_ast in valor_items]
        if not any(
            _value_projection_satisfies(query, tree, top, expression, expr_ast)
            for expr_ast in candidate_exprs
        ):
            issues.append("metric_calculation_mismatch")
    else:
        # Legacy templates may use descriptive aliases; require at least one
        # projected aggregate/ratio to match the requested calculation.
        if not any(
            _value_projection_satisfies(query, tree, top, expression, expr_ast)
            for _, expr_ast in items
        ):
            issues.append("metric_calculation_mismatch")
    return issues


def _first_value_expr(select: Any) -> Any:
    for _, expr in _projection_items(select):
        if isinstance(_unwrap(expr), (exp.Sum, exp.Avg, exp.Count, exp.Div)):
            return expr
    return select.expressions[0] if select.expressions else exp.Null()


def semantic_sql_issues(query: BusinessQuery, sql: str) -> tuple[str, ...]:
    if not sql or not str(sql).strip():
        return ("empty_sql",)
    if query.conflict:
        return ("conflicting_semantics",)
    tree = _parse_tree(sql)
    if tree is None:
        return ("sql_parse_error_or_not_select",)
    if (
        not query.expressions
        and query.output_shape is None
        and query.grouping is None
        and not query.periods
        and not query.branches
        and query.rank_direction is None
        and not query.filters
    ):
        return ("semantics_unavailable",)
    issues: list[str] = []
    issues.extend(_period_issues(query, tree))
    issues.extend(_branch_issues(query, tree))
    issues.extend(_grouping_issues(query, tree))
    issues.extend(_ranking_issues(query, tree))
    issues.extend(_filter_issues(query, tree))

    value_needed = (
        bool(query.expressions)
        or query.output_shape is not None
        or bool(query.periods)
        or bool(query.branches)
        or query.grouping is not None
    )
    if len(query.expressions) > 1:
        issues.append("expression_count_mismatch")
    elif value_needed and not query.expressions and query.output_shape is None:
        # Ranking or legacy aggregate questions still need a real aggregate
        # projection, never a literal/constant query.
        top = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
        if top is None:
            issues.append("query_shape_invalid")
        else:
            items = _projection_items(top)
            if not any(
                isinstance(
                    _unwrap(expr_ast),
                    (exp.Sum, exp.Avg, exp.Count, exp.Min, exp.Max, exp.Div),
                )
                or expr_ast.find((exp.Sum, exp.Avg, exp.Count)) is not None
                for _, expr_ast in items
            ):
                issues.append("aggregate_projection_missing")
    elif len(query.expressions) == 1:
        issues.extend(_metric_projection_issues(query, tree, query.expressions[0]))
    return tuple(issues)
