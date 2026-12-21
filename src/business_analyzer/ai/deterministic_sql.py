"""One strict deterministic parser, query plan and SQL writer for BI questions.

Every word in a question must be consumed by the query plan or be a real
filler word.  Anything else is refused instead of being silently ignored.
The model is never asked to write financial SQL.
"""

from __future__ import annotations

import bisect
import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from depotru_kernel.documents import (
    commercial_invoice_sql_in_list,
    excluded_document_sql_in_list,
)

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
_MONTH_ALT = "|".join(_MONTHS)
_NUMBERS = {
    "uno": 1,
    "un": 1,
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
    "veinte": 20,
}
_NUMBER_ALT = "|".join(sorted(_NUMBERS, key=len, reverse=True))
_WEEKDAYS = {
    "lunes": 0,
    "martes": 1,
    "miercoles": 2,
    "jueves": 3,
    "viernes": 4,
    "sabado": 5,
    "domingo": 6,
}
_WEEKDAY_INDEX = "((DATEDIFF(day, CAST('19000101' AS date), Fecha) % 7 + 7) % 7)"
_WEEKDAY_CASE = (
    f"CASE {_WEEKDAY_INDEX} "
    "WHEN 0 THEN 'Lunes' WHEN 1 THEN 'Martes' "
    "WHEN 2 THEN 'Miércoles' WHEN 3 THEN 'Jueves' "
    "WHEN 4 THEN 'Viernes' WHEN 5 THEN 'Sábado' "
    "WHEN 6 THEN 'Domingo' END"
)
_DOCS = (
    "COUNT(DISTINCT CASE WHEN NumeroDocumento IS NOT NULL THEN "
    "CONCAT(DocumentosCodigo, ':', NumeroDocumento) END)"
)
_DOCS_PLAIN = "COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento))"

_BRANCHES = (
    (("sede", "almacen"), "FED", "Almacén Principal"),
    (("almacen", "principal"), "FED", "Almacén Principal"),
    (("sika", "center"), "FEF", "Sika Center"),
    (("calle", "5"), "FET", "Calle 5"),
    (("fed",), "FED", "Almacén Principal"),
    (("fef",), "FEF", "Sika Center"),
    (("fet",), "FET", "Calle 5"),
)
_KNOWN_BRANDS = {
    "sika",
    "cemex",
    "acesco",
    "pavco",
    "euroceramica",
    "corona",
    "pintuco",
    "hylsa",
    "gricol",
    "holcim",
    "eternit",
    "pinturas",
}
_RANK_DIMS = {
    "branch",
    "brand",
    "supplier",
    "vendor",
    "product",
    "category",
    "customer",
}
_RANK_DIM_RE = (
    "sucursal(?:es)?|sede(?:s)?|marca(?:s)?|proveedor(?:es)?|"
    "vendedor(?:es)?|producto(?:s)?|articulo(?:s)?|categoria(?:s)?|"
    "cliente(?:s)?"
)
_RANK_CUE_RE = re.compile(
    r"\b(?:top|ranking|primeros?|mejor(?:es)?|peor(?:es)?|mayor(?:es)?|"
    r"menor(?:es)?|mas\s+vendid[oa]s?|menos\s+vendid[oa]s?|"
    r"mas\s+rentables?|menos\s+rentables?|con\s+mayor\s+volumen|"
    r"con\s+mejor\s+desempeno)\b"
)
_FILLER = {
    "a",
    "al",
    "como",
    "cual",
    "cuales",
    "cuanto",
    "cuanta",
    "cuantos",
    "cuantas",
    "de",
    "del",
    "dame",
    "dime",
    "el",
    "en",
    "es",
    "esta",
    "estas",
    "este",
    "estos",
    "favor",
    "fue",
    "fueron",
    "hay",
    "hubo",
    "la",
    "las",
    "le",
    "les",
    "lista",
    "listar",
    "lo",
    "los",
    "me",
    "mostrar",
    "muestra",
    "nos",
    "o",
    "para",
    "por",
    "puedo",
    "puedes",
    "que",
    "quien",
    "quienes",
    "se",
    "son",
    "su",
    "sus",
    "tuvo",
    "tuvieron",
    "un",
    "una",
    "unos",
    "unas",
    "y",
    "e",
    "ya",
}
# por is only filler inside the explicit "por favor" phrase.
_FILLER.discard("por")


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


def _business_today() -> date:
    """Closed months follow the business clock, not the server's UTC date."""
    return datetime.now(ZoneInfo(BUSINESS_TIMEZONE)).date()


def _parse_aggregate_semantics(text: str) -> Any:
    """Compatibility wrapper for the legacy semantic inspection tests."""
    from business_analyzer.ai.query_semantics import analyze_semantics

    return analyze_semantics(text)


@dataclass(frozen=True)
class PeriodWindow:
    start: str
    end: str
    label: str
    kind: str
    partial: bool = False


@dataclass(frozen=True)
class PlanFilter:
    kind: str
    value: str
    negative: bool = False


@dataclass(frozen=True)
class QueryPlan:
    raw: str
    metric: str
    tax_mode: str
    periods: tuple[PeriodWindow, ...]
    comparison: str | None = None
    grouping: str | None = None
    filters: tuple[PlanFilter, ...] = ()
    rank_n: int | None = None
    rank_direction: str = "DESC"
    rank_default_size: bool = False
    special: str | None = None
    daily_average: bool = False
    monthly: bool = False
    branch_comparison: tuple[str, str] | None = None
    minimum_documents: int | None = None
    explicit_tax: bool = False
    sql_override: str | None = None

    @property
    def vat_basis(self) -> str:
        if self.metric == "tax":
            return "iva"
        if self.tax_mode in {"sin_iva", "con_iva"}:
            return self.tax_mode
        if self.metric in {"sales", "ticket"}:
            return "con_iva"
        return "no_indicado"

    @property
    def branch_filter(self) -> PlanFilter | None:
        for item in self.filters:
            if item.kind == "branch":
                return item
        return None


@dataclass
class ParseResult:
    plan: QueryPlan | None
    failure_kind: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class RenderedQuery:
    """SQL plus an explicit record of the plan features consumed to write it."""

    sql: str
    renderer: str
    consumed_features: frozenset[str]
    result_schema: tuple[str, ...] = ()
    grouping_keys: tuple[str, ...] = ()
    comparison_labels: tuple[str, ...] = ()


class DeterministicRoute:
    """One of supported SQL, explicit refusal, or unrecognized for model flow."""

    def __init__(
        self,
        kind: str,
        *,
        sql: str | None = None,
        failure_kind: str | None = None,
        message: str | None = None,
    ) -> None:
        self.kind = kind
        self.sql = sql
        self.failure_kind = failure_kind
        self.message = message


class DeterministicRefusal(Exception):
    """Typed refusal raised before cache lookup or model invocation."""

    def __init__(self, failure_kind: str, message: str) -> None:
        super().__init__(message)
        self.failure_kind = failure_kind
        self.message = message


class _TokenView:
    """Token stream with a used mask; matches run over the unused sequence."""

    def __init__(self, tokens: list[str]) -> None:
        self.tokens = tokens
        self.used = [False] * len(tokens)
        self._match_indices: dict[re.Match[str], list[int]] = {}

    def _unused(self) -> tuple[str, list[int], list[int]]:
        indices: list[int] = []
        starts: list[int] = []
        pieces: list[str] = []
        cursor = 0
        previous = -1
        for index, used in enumerate(self.used):
            if used:
                continue
            if previous != -1 and index != previous + 1:
                pieces.append("_ ")
                cursor += 2
            indices.append(index)
            starts.append(cursor)
            pieces.append(self.tokens[index] + " ")
            cursor += len(self.tokens[index]) + 1
            previous = index
        text = "".join(pieces).rstrip()
        return text, indices, starts

    def free(self, start: int, end: int) -> bool:
        return not any(self.used[start:end])

    def consume(self, match: re.Match[str]) -> None:
        indices = self._match_indices.get(match)
        if indices is None:
            # Compatibility for callers that hold a match from a previous find.
            return
        for index in indices:
            self.used[index] = True

    def find(
        self, pattern: str, flags: int = 0, *, start: int = 0
    ) -> tuple[re.Match[str], int, int] | None:
        text, indices, starts = self._unused()
        if not text:
            return None
        start_to_pos = {pos: pos_index for pos_index, pos in enumerate(starts)}
        regex = re.compile(pattern, flags)
        pos = max(0, start)
        while pos <= len(text):
            match = regex.search(text, pos)
            if match is None:
                return None
            if match.start() not in start_to_pos:
                pos = match.start() + 1
                continue
            ua = start_to_pos[match.start()]
            ub = bisect.bisect_right(starts, max(match.end() - 1, match.start())) - 1
            if ub >= len(indices) or match.end() != starts[ub] + len(
                self.tokens[indices[ub]]
            ):
                pos = match.start() + 1
                continue
            chosen = indices[ua : ub + 1]
            if any(self.used[index] for index in chosen):
                pos = match.start() + 1
                continue
            self._match_indices[match] = chosen
            return match, chosen[0], chosen[-1]
        return None

    def consume_pattern(
        self, pattern: str, flags: int = 0
    ) -> tuple[re.Match[str], int, int] | None:
        found = self.find(pattern, flags)
        if found is None:
            return None
        match, _a, _b = found
        self.consume(match)
        return found

    def consume_all(self, pattern: str, flags: int = 0) -> list[re.Match[str]]:
        found: list[re.Match[str]] = []
        while True:
            result = self.consume_pattern(pattern, flags)
            if result is None:
                return found
            found.append(result[0])

    def unused_text(self) -> str:
        return " ".join(self.unused_tokens())

    def unused_tokens(self) -> list[str]:
        return [
            token for index, token in enumerate(self.tokens) if not self.used[index]
        ]


def _window(year: int, month: int) -> tuple[str, str]:
    start = f"{year:04d}-{month:02d}-01"
    if month == 12:
        end = date(year + 1, 1, 1).isoformat()
    else:
        end = date(year, month + 1, 1).isoformat()
    return start, end


def _month_label(year: int, month: int) -> str:
    return f"{month:02d}/{year}"


def _range_label(start: str, end_exclusive: str) -> str:
    end_date = date.fromisoformat(end_exclusive) - timedelta(days=1)
    return f"{start} a {end_date.isoformat()}"


def _consume_periods(view: _TokenView) -> tuple[list[PeriodWindow], bool, str | None]:
    periods: list[PeriodWindow] = []
    today = _business_today()
    monthly = False
    error: str | None = None

    # Explicit date ranges: "entre el 2 y el 8 de noviembre de 2026",
    # "del 1 al 15 de noviembre de 2026".
    range_pattern = (
        r"\b(?:entre\s+(?:el\s+)?|del\s+|desde\s+el\s+)"
        r"(\d{1,2})\s+(?:y|al|hasta(?:\s+el)?)\s+(?:el\s+)?"
        r"(\d{1,2})\s+de\s+(?:" + _MONTH_ALT + r")\s+de\s+((?:19|20)\d{2})\b"
    )
    while True:
        found = view.consume_pattern(range_pattern)
        if found is None:
            break
        match = found[0]
        # Recover the month from the matched text.
        month_match = re.search(
            rf"\b({_MONTH_ALT})\s+de\s+((?:19|20)\d{{2}})\b", match.group(0)
        )
        if month_match is None:
            return periods, monthly, "Fecha no válida."
        first, last = int(match.group(1)), int(match.group(2))
        month = _MONTHS[month_match.group(1)]
        year = int(match.group(3))
        if year > today.year or (year == today.year and month >= today.month):
            return periods, monthly, "El rango incluye un periodo aún no cerrado."
        max_day = calendar.monthrange(year, month)[1]
        if not (1 <= first <= last <= max_day):
            return periods, monthly, "Rango de fechas no válido."
        start = date(year, month, first).isoformat()
        end = (date(year, month, last) + timedelta(days=1)).isoformat()
        periods.append(
            PeriodWindow(
                start=start,
                end=end,
                label=_range_label(start, end),
                kind="range",
                partial=False,
            )
        )

    # Explicit monthly ranges: "cada mes de 2025 hasta junio" / "cada mes de 2024".
    monthly_pattern = (
        r"\bcada\s+mes\s+(?:de|del)\s+(?:el\s+)?(?:ano\s+)?"
        r"((?:19|20)\d{2})(?:\s+hasta\s+(" + _MONTH_ALT + r"))?\b"
    )
    while True:
        found = view.consume_pattern(monthly_pattern)
        if found is None:
            break
        match = found[0]
        year = int(match.group(1))
        if year > today.year:
            return periods, monthly, "El periodo mensual está en el futuro."
        start = f"{year:04d}-01-01"
        first_current_month = f"{today.year:04d}-{today.month:02d}-01"
        if match.group(2):
            end_month = _MONTHS[match.group(2)]
            _, end = _window(year, end_month)
        elif year < today.year:
            end = f"{year + 1:04d}-01-01"
        else:
            end = first_current_month
        if end > first_current_month:
            return periods, monthly, "El periodo mensual incluye un mes aún no cerrado."
        if end <= start:
            return periods, monthly, "Periodo mensual vacío."
        end_inclusive = (date.fromisoformat(end) - timedelta(days=1)).isoformat()
        periods.append(
            PeriodWindow(
                start=start,
                end=end,
                label=f"{start} a {end_inclusive} (por mes)",
                kind="monthly",
                partial=year == today.year and end == first_current_month,
            )
        )
        monthly = True

    # Relative periods.
    relative_patterns: tuple[tuple[str, str], ...] = (
        (
            r"\b(?:este\s+ano|ano\s+actual|ano\s+en\s+curso)\b",
            "current_year",
        ),
        (
            r"\b(?:este\s+mes|mes\s+actual|mes\s+en\s+curso)\b",
            "current_month",
        ),
        (
            r"\b(?:el\s+)?(?:mes\s+pasado|mes\s+anterior|ultimo\s+mes)\b",
            "previous_month",
        ),
        (r"\b(?:los\s+)?ultimos?\s+(\d{1,3})\s+dias?\b", "last_days"),
        (r"\bhoy\b", "today"),
        (r"\bayer\b", "yesterday"),
    )
    for pattern, kind in relative_patterns:
        while True:
            found = view.consume_pattern(pattern)
            if found is None:
                break
            match = found[0]
            if kind == "current_year":
                start = f"{today.year:04d}-01-01"
                end = (today + timedelta(days=1)).isoformat()
                label = f"{start} a {today.isoformat()} (en curso)"
                periods.append(PeriodWindow(start, end, label, "year", True))
            elif kind == "current_month":
                start = f"{today.year:04d}-{today.month:02d}-01"
                end = (today + timedelta(days=1)).isoformat()
                label = f"{start} a {today.isoformat()} (en curso)"
                periods.append(PeriodWindow(start, end, label, "month", True))
            elif kind == "previous_month":
                first_this = date(today.year, today.month, 1)
                last_prev = first_this - timedelta(days=1)
                start = last_prev.replace(day=1).isoformat()
                end = first_this.isoformat()
                periods.append(
                    PeriodWindow(
                        start,
                        end,
                        _month_label(last_prev.year, last_prev.month),
                        "month",
                        False,
                    )
                )
            elif kind == "last_days":
                count = int(match.group(1))
                if not 1 <= count <= 365:
                    return periods, monthly, "Número de días fuera de rango."
                start_date = today - timedelta(days=count - 1)
                start = start_date.isoformat()
                end = (today + timedelta(days=1)).isoformat()
                label = f"Últimos {count} días ({start} a {today.isoformat()})"
                periods.append(PeriodWindow(start, end, label, "last_days", True))
            elif kind == "today":
                start = today.isoformat()
                end = (today + timedelta(days=1)).isoformat()
                periods.append(
                    PeriodWindow(start, end, f"{start} (día en curso)", "day", True)
                )
            else:
                yesterday = today - timedelta(days=1)
                start = yesterday.isoformat()
                end = today.isoformat()
                periods.append(PeriodWindow(start, end, start, "day", False))

    # Month + year pairs.
    month_year_pattern = rf"\b({_MONTH_ALT})\s+(?:de\s+)?((?:19|20)\d{{2}})\b"
    while True:
        found = view.consume_pattern(month_year_pattern)
        if found is None:
            break
        match = found[0]
        month = _MONTHS[match.group(1)]
        year = int(match.group(2))
        if (year, month) >= (today.year, today.month):
            return periods, monthly, "El mes solicitado no está cerrado."
        start, end = _window(year, month)
        periods.append(
            PeriodWindow(
                start,
                end,
                _month_label(year, month),
                "month",
                False,
            )
        )

    # "mensual"/"mensuales" cues (the year itself is consumed below).
    if view.consume_pattern(r"\bmensual(?:es)?\b") is not None:
        monthly = True

    # Remaining explicit years.
    for index, token in enumerate(view.tokens):
        if view.used[index] or not re.fullmatch(r"(?:19|20)\d{2}", token):
            continue
        year = int(token)
        if year > today.year:
            return periods, monthly, "El año solicitado está en el futuro."
        # consume optional "ano"/"año" immediately before the year
        start_index = index
        if index > 0 and not view.used[index - 1] and view.tokens[index - 1] == "ano":
            start_index = index - 1
        if not view.free(start_index, index + 1):
            continue
        for used_index in range(start_index, index + 1):
            view.used[used_index] = True
        start = f"{year:04d}-01-01"
        if year < today.year:
            end = f"{year + 1:04d}-01-01"
            periods.append(PeriodWindow(start, end, str(year), "year", False))
        else:
            end = (today + timedelta(days=1)).isoformat()
            periods.append(
                PeriodWindow(
                    start,
                    end,
                    f"{start} a {today.isoformat()} (en curso)",
                    "year",
                    True,
                )
            )

    return periods, monthly, error


def _branch_spans(view: _TokenView) -> list[tuple[int, int, str, str, bool]]:
    """Return (start, end, code, label, negative) branch occurrences."""
    found: list[tuple[int, int, str, str, bool]] = []
    occupied: set[int] = set()
    for start in range(len(view.tokens)):
        if view.used[start] or start in occupied:
            continue
        for words, code, label in _BRANCHES:
            end = start + len(words)
            if end > len(view.tokens):
                continue
            if view.tokens[start:end] != list(words):
                continue
            span_start = start
            span_end = end
            # Include an explicit "sucursal"/"sede" noun for filters such as
            # "de la sucursal FEF", unless the noun belongs to a group phrase
            # ("cada sucursal FED, FEF y FET").
            if (
                start > 0
                and not view.used[start - 1]
                and view.tokens[start - 1] in {"sucursal", "sede", "codigo"}
            ):
                before = start - 2
                if before >= 0 and view.tokens[before] in {"cada", "por"}:
                    pass
                else:
                    span_start = start - 1
            negative = False
            if (
                span_start > 0
                and not view.used[span_start - 1]
                and view.tokens[span_start - 1] == "sin"
            ):
                negative = True
                span_start -= 1
            if any(index in occupied for index in range(span_start, span_end)):
                continue
            if any(view.used[i] for i in range(span_start, span_end)):
                continue
            found.append((span_start, span_end, code, label, negative))
            occupied.update(range(span_start, span_end))
            break
    return found


def _consume_branch_phrases(
    view: _TokenView, tokens: list[str], comparison_cue: bool
) -> tuple[list[PlanFilter], tuple[str, str] | None, str | None]:
    spans = _branch_spans(view)
    for start, end, _code, _label, _negative in spans:
        for index in range(start, end):
            view.used[index] = True
    if len(spans) >= 2:
        first_start = min(item[0] for item in spans)
        last_end = max(item[1] for item in spans)
        for index in range(first_start, last_end):
            if not view.used[index] and view.tokens[index] in {"y", "o", "e"}:
                view.used[index] = True
    if spans:
        for index, token in enumerate(view.tokens):
            if token == "entre" and not view.used[index]:
                view.used[index] = True
    filters: list[PlanFilter] = []
    branch_compare: tuple[str, str] | None = None
    if not spans:
        return filters, branch_compare, None
    codes = [item[2] for item in spans]
    negatives = [item[4] for item in spans]
    if len(set(codes)) != len(codes):
        return [], None, "Sucursal repetida."
    if any(negatives) and len(spans) > 1:
        return [], None, "No se pueden combinar sucursales positivas y negativas."
    if len(spans) > 2 and comparison_cue:
        return [], None, "Solo se puede comparar hasta dos sucursales a la vez."
    if len(spans) == 2:
        context_list = bool(
            re.search(
                r"\b(?:sucursales|sede|cada\s+sucursal)\b",
                " ".join(tokens),
            )
        )
        if comparison_cue:
            branch_compare = (codes[0], codes[1])
            return filters, branch_compare, None
        if context_list:
            filters.append(PlanFilter("branch_in", ",".join(codes)))
            return filters, None, None
        return [], None, "La pregunta mezcla dos sucursales sin comparación explícita."
    if len(spans) > 2:
        if re.search(
            r"\b(?:sucursales|cada\s+sucursal|cada\s+sede)\b", " ".join(tokens)
        ):
            filters.append(PlanFilter("branch_in", ",".join(codes)))
            return filters, None, None
        return [], None, "Lista de sucursales no soportada."
    code = codes[0]
    negative = negatives[0]
    if negative and any(
        view.tokens[i] in {"la", "el"} for i in range(len(view.tokens)) if i < 0
    ):
        pass
    filters.append(PlanFilter("branch", code, negative))
    return filters, branch_compare, None


def _parse_filters(
    view: _TokenView, tokens: list[str], state: dict[str, Any]
) -> tuple[list[PlanFilter], str | None]:
    filters: list[PlanFilter] = []
    non_branch: set[str] = set()

    def add_filter(kind: str, value: str, negative: bool = False) -> str | None:
        if kind != "branch" and kind not in {"warehouse", "category_informed"}:
            if kind in non_branch:
                return f"Filtro repetido en {kind}."
            non_branch.add(kind)
        elif kind == "warehouse":
            if kind in non_branch:
                return "Filtro de bodega repetido."
            non_branch.add(kind)
        filters.append(PlanFilter(kind, value, negative))
        return None

    # Negated filters first so "sin marca X" is not read as positive.
    negative_patterns = (
        (r"\bsin\s+(?:la\s+|el\s+)?marca\s+([a-z0-9]+)\b", "brand"),
        (r"\bsin\s+(?:el\s+|la\s+)?proveedor\s+([a-z0-9]+)\b", "supplier"),
        (r"\bsin\s+(?:el\s+|la\s+)?categoria\s+([a-z0-9]+)\b", "category"),
        (r"\bsin\s+(?:el\s+|la\s+)?articulo\s+([a-z0-9]+)\b", "product"),
        (r"\bsin\s+(?:el\s+|la\s+)?producto\s+([a-z0-9]+)\b", "product"),
        (r"\bsin\s+(?:el\s+|la\s+)?bodega\s+([a-z0-9]{2,})\b", "warehouse"),
    )
    for pattern, kind in negative_patterns:
        while True:
            found = view.find(pattern)
            if found is None:
                break
            match = found[0]
            view.consume(match)
            value = match.group(1).upper()
            if kind == "warehouse":
                err = add_filter("warehouse", value, True)
            else:
                err = add_filter(kind, value, True)
            if err:
                return [], err

    filter_stop = {
        "mas",
        "menos",
        "con",
        "sin",
        "por",
        "cada",
        "que",
        "en",
        "del",
        "de",
        "los",
        "las",
        "vendidos",
        "vendidas",
        "vendido",
        "vendida",
        "mayor",
        "menor",
        "mejor",
        "peor",
        "tuvieron",
        "para",
        "al",
        "la",
        "el",
        "una",
        "un",
        "o",
        "y",
        "comparada",
        "comparadas",
        "comparado",
        "sobre",
        "entre",
    }
    # Product brand phrases such as "productos CEMEX" or "productos de SIKA".
    product_brand_re = r"\bproductos?\s+(?:de\s+|del\s+)?([a-z0-9]{3,})\b"
    scan_from = 0
    while True:
        found = view.find(product_brand_re, start=scan_from)
        if found is None:
            break
        match = found[0]
        value = match.group(1)
        if value in filter_stop or value in _FILLER or value in _MONTHS:
            scan_from = match.end()
            continue
        view.consume(match)
        err = add_filter("brand", value.upper())
        if err:
            return [], err
        state["rank_dim_hint"] = "product"

    # Explicit brand filters: "de la marca SIKA", "marca SIKA".
    brand_pattern = r"\b(?:de\s+)?(?:la\s+|el\s+)?marca\s+([a-z0-9][a-z0-9_-]*)\b"
    scan_from = 0
    while True:
        found = view.find(brand_pattern, start=scan_from)
        if found is None:
            break
        match = found[0]
        value = match.group(1)
        if (
            value in filter_stop
            or value in _FILLER
            or value in _MONTHS
            or value.isdigit()
        ):
            scan_from = match.end()
            continue
        view.consume(match)
        err = add_filter("brand", value.upper())
        if err:
            return [], err

    # Short brand filters such as "Ventas sin IVA de SIKA".
    short_brand_pattern = (
        r"\b(?:de|del)\s+("
        + "|".join(sorted(_KNOWN_BRANDS, key=len, reverse=True))
        + r")\b"
    )
    scan_from = 0
    while True:
        found = view.find(short_brand_pattern, start=scan_from)
        if found is None:
            break
        match = found[0]
        value = match.group(1)
        if value in filter_stop or value in _FILLER or value in _MONTHS:
            scan_from = match.end()
            continue
        view.consume(match)
        err = add_filter("brand", value.upper())
        if err:
            return [], err

    # Supplier filter.
    supplier_pattern = (
        r"\b(?:de\s+|del\s+)?(?:el\s+|la\s+)?proveedor\s+([a-z0-9][a-z0-9_-]*)\b"
    )
    scan_from = 0
    while True:
        found = view.find(supplier_pattern, start=scan_from)
        if found is None:
            break
        match = found[0]
        value = match.group(1)
        if value in filter_stop or value in _FILLER or value in _MONTHS:
            scan_from = match.end()
            continue
        view.consume(match)
        err = add_filter("supplier", value.upper())
        if err:
            return [], err

    # Category filter: allow a multi-word category name until a stop token.
    for index, token in enumerate(view.tokens):
        if view.used[index] or token != "categoria":
            continue
        cursor = index + 1
        if cursor < len(view.tokens) and view.tokens[cursor] == "de":
            cursor += 1
        if cursor >= len(view.tokens) or view.used[cursor]:
            continue
        if view.tokens[cursor] in {"informada", "distintas", "distinta"}:
            continue
        stop_words = {
            "en",
            "de",
            "del",
            "por",
            "cada",
            "con",
            "sin",
            "que",
            "y",
            "o",
            "comparada",
            "comparadas",
            "comparado",
            "la",
            "el",
            "los",
            "las",
        }
        words: list[str] = []
        while cursor < len(view.tokens):
            if view.used[cursor]:
                break
            part = view.tokens[cursor]
            if part in stop_words:
                break
            if part in _MONTHS or re.fullmatch(r"(?:19|20)\d{2}", part):
                break
            words.append(part)
            cursor += 1
        if not words:
            continue
        view.used[index] = True
        for used_index in range(index + 1, cursor):
            if view.tokens[used_index] == "de" and used_index == index + 1:
                view.used[used_index] = True
            else:
                view.used[used_index] = True
        err = add_filter("category", " ".join(words).upper())
        if err:
            return [], err

    # Product code filter ("del articulo ABC123").
    product_filter_re = (
        r"\b(?:del\s+|de\s+la\s+)?(?:articulo|producto)\s+([a-z0-9][a-z0-9_-]*)\b"
    )
    scan_from = 0
    while True:
        found = view.find(product_filter_re, start=scan_from)
        if found is None:
            break
        match = found[0]
        value = match.group(1)
        if (
            value in filter_stop
            or value in _FILLER
            or value in _MONTHS
            or value.isdigit()
        ):
            scan_from = match.end()
            continue
        view.consume(match)
        err = add_filter("product", value.upper())
        if err:
            return [], err

    # Warehouse/bodega filter (e.g. "de la bodega FLO").
    warehouse_pattern = r"\b(?:de\s+|del\s+)?(?:la\s+|el\s+)?bodega\s+([a-z0-9]{2,})\b"
    scan_from = 0
    while True:
        found = view.find(warehouse_pattern, start=scan_from)
        if found is None:
            break
        match = found[0]
        value = match.group(1)
        if value in filter_stop or value in _FILLER or value in _MONTHS:
            scan_from = match.end()
            continue
        view.consume(match)
        err = add_filter("warehouse", value.upper())
        if err:
            return [], err

    # Vendor code or name filter. "por vendedor" followed by a stop token is
    # a grouping phrase and must stay for the group parser.
    vendor_code_pattern = r"\b(?:por\s+|del?\s+)?vendedor\s+(\d{1,6})\b"
    while True:
        found = view.consume_pattern(vendor_code_pattern)
        if found is None:
            break
        match = found[0]
        err = add_filter("vendor_code", match.group(1))
        if err:
            return [], err

    vendor_name_pattern = r"\b(?:por\s+|del?\s+)?vendedor\s+([a-z][a-z ]*)\b"
    while True:
        found = view.find(vendor_name_pattern)
        if found is None:
            break
        match = found[0]
        name_tokens = match.group(1).split()
        stop = {
            "en",
            "de",
            "del",
            "por",
            "cada",
            "con",
            "sin",
            "y",
            "o",
            "que",
            "la",
            "el",
            "los",
            "las",
            "este",
            "esta",
            "mes",
            "ano",
            "comparada",
            "comparadas",
            "vs",
            "versus",
            "contra",
            "frente",
        }
        trimmed: list[str] = []
        for token in name_tokens:
            if (
                token in stop
                or token in _MONTHS
                or re.fullmatch(r"(?:19|20)\d{2}", token)
            ):
                break
            trimmed.append(token)
        if not trimmed:
            break
        # Consume exactly the matched span that needs to be used; the regex
        # already includes the optional prefix and trimmed name.
        if len(trimmed) != len(name_tokens):
            # Re-match a shorter phrase ending at the trimmed token.
            suffix = " ".join(trimmed)
            pattern = r"\b(?:por\s+|del?\s+)?vendedor\s+" + re.escape(suffix) + r"\b"
            found2 = view.consume_pattern(pattern)
            if found2 is None:
                break
            name = suffix
        else:
            view.consume(match)
            name = " ".join(trimmed)
        if name in {"por", "cada", "que", "con"}:
            break
        err = add_filter("vendor_name", " ".join(part.upper() for part in name.split()))
        if err:
            return [], err

    # Category informed filter.
    while True:
        found = view.consume_pattern(r"\bsin\s+categoria\s+informada\b")
        if found is None:
            break
        filters.append(PlanFilter("category_informed", "", True))
    while True:
        found = view.consume_pattern(r"\bcon\s+categoria\s+informada\b")
        if found is None:
            break
        filters.append(PlanFilter("category_informed", "", False))

    remaining_nonbranch = [f for f in filters if f.kind not in {"branch"}]
    if len({f.kind for f in remaining_nonbranch}) > 1:
        return [], "No se pueden combinar esos filtros."
    return filters, None


def _parse_rank(
    view: _TokenView, tokens: list[str], state: dict[str, Any]
) -> tuple[str | None, str | None]:
    rank_n: int | None = None
    explicit_size = False
    direction = "DESC"
    grouping: str | None = state.get("grouping")
    raw = " ".join(tokens)
    if not _RANK_CUE_RE.search(raw) and not re.search(r"\btop\b", raw):
        return None, None

    def set_rank(n: int | None, dim: str, desc: bool = True) -> None:
        nonlocal rank_n, explicit_size, direction, grouping
        if rank_n is not None:
            return
        rank_n = n if n is not None else 10
        explicit_size = n is not None
        direction = "DESC" if desc else "ASC"
        if grouping is not None and grouping != dim:
            state[
                "rank_error"
            ] = "La dimensión de ranking no coincide con la agrupación."
        grouping = dim

    def parse_number(token: str | None) -> int | None:
        if not token:
            return None
        if token.isdigit():
            value: int | None = int(token)
        else:
            value = _NUMBERS.get(token)
        return value if value is not None and 1 <= value <= 20 else None

    # top [N] [dim]
    patterns = (
        (
            r"\btop\s+(?:(\d{1,2}|" + _NUMBER_ALT + r")\s+)?"
            r"(?:(?:los|las)\s+)?(?:(?:mejores|peores|mayores|menores)\s+)?("
            + _RANK_DIM_RE
            + r")\b",
            True,
        ),
        (
            r"\b(" + _RANK_DIM_RE + r")\s+top\b",
            True,
        ),
        (
            r"\b(?:los|las)\s+(\d{1,2}|"
            + _NUMBER_ALT
            + r")\s+(?:(?:mejores|peores|mayores|menores)\s+)?("
            + _RANK_DIM_RE
            + r")\b",
            True,
        ),
        (
            r"\b(\d{1,2}|"
            + _NUMBER_ALT
            + r")\s+(?:(?:mejores|peores|mayores|menores)\s+)?("
            + _RANK_DIM_RE
            + r")\b",
            True,
        ),
        (
            r"\b(" + _RANK_DIM_RE + r")\s+(?:con\s+)?"
            r"(mayor(?:es)?|menor(?:es)?|mejor(?:es)?|peor(?:es)?|"
            r"mas\s+vendid[oa]s?|menos\s+vendid[oa]s?|"
            r"mas\s+rentables?|menos\s+rentables?|"
            r"con\s+mejor\s+desempeno|con\s+mayor\s+volumen)\b",
            False,
        ),
    )
    found_any = False
    for pattern, numbered in patterns:
        while True:
            found = view.consume_pattern(pattern)
            if found is None:
                break
            match = found[0]
            found_any = True
            if numbered and pattern.startswith(r"\btop"):
                number_token = (
                    match.group(1) if match.lastindex and match.lastindex >= 2 else None
                )
                dim_token = (
                    match.group(2)
                    if match.lastindex and match.lastindex >= 2
                    else match.group(1)
                )
                phrase = match.group(0)
                desc = not re.search(r"\b(?:peor|menor)", phrase)
            elif pattern.startswith(r"\b(" + _RANK_DIM_RE + r")\s+top"):
                number_token = None
                dim_token = match.group(1)
                desc = True
            elif numbered:
                number_token = match.group(1)
                dim_token = match.group(2)
                desc = not re.search(r"\b(?:peor|menor)", match.group(0))
            else:
                number_token = None
                dim_token = match.group(1)
                marker = match.group(2)
                desc = not re.search(r"\b(?:menor|menos|peor)", marker)
            # Determine dimension from alias token or preceding product hint.
            dim = _dimension_from_token(dim_token)
            if dim is None:
                continue
            n = parse_number(number_token)
            if number_token is not None and n is None:
                continue
            set_rank(n, dim, desc)
            # Consume any trailing "mas/menos vendidos" or "con mayor" phrase.
            while True:
                trailing = view.consume_pattern(r"\b(?:mas|menos)\s+vendid[oa]s?\b")
                if trailing is None:
                    break
                if re.search(r"\bmenos\b", trailing[0].group(0)):
                    direction = "ASC"
            while True:
                trailing = view.consume_pattern(
                    r"\bcon\s+(?:mayor(?:es)?|menor(?:es)?|mejor(?:es)?|peor(?:es)?)\b"
                )
                if trailing is None:
                    break
                if re.search(r"\b(?:menor|peor)", trailing[0].group(0)):
                    direction = "ASC"
            while view.consume_pattern(r"\b(?:desempeno|volumen)\b") is not None:
                pass
            break
        if found_any:
            break

    if not found_any:
        # "productos ACESCO más vendidos" / "Productos de SIKA más vendidos"
        # where the product noun was consumed by the brand filter.
        if state.get("rank_dim_hint") == "product":
            found = view.consume_pattern(r"\b(?:mas|menos)\s+vendid[oa]s?\b")
            if found is not None:
                desc = not re.search(r"\bmenos\b", found[0].group(0))
                set_rank(None, "product", desc)
                found_any = True
        if not found_any:
            # "Vendedores con mejor desempeño este mes"
            found = view.consume_pattern(
                r"\b(" + _RANK_DIM_RE + r")\s+con\s+mejor\s+desempeno\b"
            )
            if found is not None:
                dim = _dimension_from_token(found[0].group(1))
                if dim:
                    set_rank(None, dim, True)
                    found_any = True
    if not found_any:
        return None, None
    if state.get("rank_error"):
        return None, state["rank_error"]
    state["rank_n"] = rank_n
    state["rank_direction"] = direction
    state["rank_default_size"] = not explicit_size
    state["grouping"] = grouping
    return grouping, None


def _dimension_from_token(token: str) -> str | None:
    token = token.lower()
    if token.startswith(("sucursal", "sede")):
        return "branch"
    if token.startswith("marca"):
        return "brand"
    if token.startswith("proveedor"):
        return "supplier"
    if token.startswith("vendedor"):
        return "vendor"
    if token.startswith(("producto", "articulo")):
        return "product"
    if token.startswith("categoria"):
        return "category"
    if token.startswith("cliente"):
        return "customer"
    if token.startswith("dia"):
        return "day"
    return None


def _parse_grouping(
    view: _TokenView, tokens: list[str], state: dict[str, Any]
) -> tuple[str | None, str | None]:
    grouping: str | None = state.get("grouping")
    monthly = bool(state.get("monthly"))

    # Credit vs cash is a special grouping and may contain "vs" consumed
    # earlier as a comparison marker; match the remaining words too.
    credit = view.find(
        r"\b(?:a\s+|al\s+)?credito\s+(?:el\s+)?contado\b"
        r"|\b(?:a\s+|al\s+)?contado\s+(?:el\s+)?credito\b"
    )
    if credit is not None:
        view.consume(credit[0])
        if grouping not in {None, "credit_cash"}:
            return None, "La agrupación por crédito/contado no se puede combinar."
        grouping = "credit_cash"

    # Document type special.
    document_type = view.consume_pattern(
        r"\b(?:por\s+|cada\s+)?tipo\s+de\s+documento\b"
    )
    if document_type is not None:
        if grouping not in {None, "document_type"}:
            return None, "La agrupación por tipo de documento no se puede combinar."
        grouping = "document_type"

    # Weekday grouping: "cada día de la semana" / "por día de la semana".
    weekday_group = view.consume_pattern(
        r"\b(?:por|cada)\s+(?:el\s+|la\s+)?dia\s+de\s+la\s+semana\b"
    )
    if weekday_group is not None:
        if grouping not in {None, "weekday"}:
            return None, "Solo se permite una agrupación."
        grouping = "weekday"

    # Monthly cues.
    while True:
        found = view.consume_pattern(r"\b(?:por|cada)\s+mes\b")
        if found is None:
            break
        if grouping not in {None, "month"}:
            return None, "Solo se permite una agrupación."
        grouping = "month"
        monthly = True
    if view.find(r"\bmensual(?:es)?\b") is not None:
        # Monthly cue may already have been consumed by the period parser.
        if view.consume_pattern(r"\bmensual(?:es)?\b") is not None:
            monthly = True
        if grouping not in {None, "month"}:
            return None, "Solo se permite una agrupación."
        grouping = "month"

    # Generic "por/cada <dimension>".
    group_pattern = (
        r"\b(?:por|cada)\s+(?:(?:la|el|los|las)\s+)?("
        + "|".join(
            [
                "sucursal(?:es)?",
                "sede(?:s)?",
                "marca(?:s)?",
                "proveedor(?:es)?",
                "vendedor(?:es)?",
                "producto(?:s)?",
                "articulo(?:s)?",
                "categoria(?:s)?",
                "cliente(?:s)?",
                "dia(?:s)?",
                "mes(?:es)?",
            ]
        )
        + r")\b"
    )
    while True:
        found = view.consume_pattern(group_pattern)
        if found is None:
            break
        dim = _dimension_from_token(found[0].group(1))
        if dim is None:
            return None, "Agrupación no soportada."
        if dim == "month":
            monthly = True
        if grouping not in {None, dim}:
            return None, "Solo se permite una agrupación."
        if grouping == dim and grouping != "month":
            return None, "Agrupación repetida."
        grouping = dim

    if state.get("monthly_cue") and grouping is None:
        grouping = "month"
        monthly = True
    if grouping == "month":
        monthly = True
    state["grouping"] = grouping
    state["monthly"] = monthly
    return grouping, None


def _parse_metric(
    view: _TokenView, tokens: list[str], state: dict[str, Any]
) -> tuple[str | None, str | None, str | None, str | None]:
    """Return (metric, tax_mode, special, error)."""
    metric: str | None = None
    special: str | None = None
    minimum_docs: int | None = None
    tax_mode = state.get("tax_mode", "none")
    explicit_tax = state.get("explicit_tax", False)
    daily_average = False
    found_sales_noun = any(token in {"venta", "ventas"} for token in tokens)

    def set_metric(name: str, *, allow_duplicate: bool = False) -> str | None:
        nonlocal metric
        if metric is not None and metric != name and not allow_duplicate:
            return "La pregunta combina más de un cálculo."
        metric = name
        return None

    # Daily average prefix is a modifier, not a standalone metric.
    if (
        view.consume_pattern(r"\b(?:promedio|media)\s+diari[oa]s?(?:\s+(?:de|del))?\b")
        is not None
    ):
        daily_average = True

    # Anonymous customer set.
    if (
        view.consume_pattern(
            r"\bconjunto\s+anonimizado\s+de\s+clientes(?:\s+que\s+compraron)?\b"
        )
        is not None
    ):
        err = set_metric("special")
        if err:
            return None, tax_mode, special, err
        special = "anonymous_customers"
        metric = "special"

    # Customers who bought at least N distinct documents.
    freq = view.consume_pattern(
        r"\b(?:cuantos?\s+)?clientes?\s+compraron\s+en\s+al\s+menos\s+"
        r"(\d{1,2}|" + _NUMBER_ALT + r")\s+documentos?\b"
    )
    if freq is not None:
        token = freq[0].group(1)
        minimum_docs = int(token) if token.isdigit() else _NUMBERS.get(token)
        if minimum_docs is None or not 1 <= minimum_docs <= 20:
            return None, tax_mode, special, "Número de documentos fuera de rango."
        err = set_metric("special")
        if err:
            return None, tax_mode, special, err
        special = "frequent_customers"
        metric = "special"

    # Returns and negative values.
    returns_patterns = (
        r"\bventas?(?:\s+_)*\s+de\s+las\s+devolucion(?:es)?\b",
        r"\bvalor(?:\s+_)*\s+devuelto\b",
        r"\bvalor(?:\s+_)*\s+de\s+las\s+lineas\s+con\s+cantidad(?:es)?\s+negativa(?:s)?\b",
        r"\bvalor(?:\s+_)*\s+de\s+las\s+cantidad(?:es)?\s+negativas?\b",
        r"\bvalor(?:\s+_)*\s+de\s+las\s+devolucion(?:es)?\b",
        r"\bdevolucion(?:es)?\b",
    )
    for pattern in returns_patterns:
        found = view.consume_pattern(pattern)
        if found is not None:
            err = set_metric("returns")
            if err:
                return None, tax_mode, special, err
            metric = "returns"
            break

    # Count products with negative gross profit.
    for pattern, name in (
        (
            r"\b(?:cuantos?\s+)?productos?\s+tuvieron\s+utilidad\s+bruta\s+negativa\b",
            "negative_profit_products",
        ),
        (
            r"\b(?:cuantas?\s+)?lineas?\s+(?:con\s+)?cantidad(?:es)?\s+negativa(?:s)?\b",
            "count_negative_lines",
        ),
        (
            r"\b(?:cuantos?\s+)?documentos?\s+tuvieron\s+alguna\s+cantidad\s+negativa\b",
            "count_negative_documents",
        ),
        (
            r"\b(?:que\s+)?sucursal(?:es)?(?:\s+_)*\s+tuvieron\s+lineas?\b",
            "branch_members",
        ),
    ):
        found = view.consume_pattern(pattern)
        if found is not None:
            if name in {"count_negative_lines", "count_negative_documents"}:
                err = set_metric(name)
                if err:
                    return None, tax_mode, special, err
                metric = name
            else:
                err = set_metric("special")
                if err:
                    return None, tax_mode, special, err
                special = name
                metric = "special"

    # Negative quantity.
    if (
        view.consume_pattern(r"\b(?:cantidad(?:es)?|unidad(?:es)?)\s+negativas?\b")
        is not None
    ):
        err = set_metric("quantity_negative")
        if err:
            return None, tax_mode, special, err
        metric = "quantity_negative"

    # Positive quantity filter phrase.
    if (
        view.consume_pattern(
            r"\b(?:solo\s+|solamente\s+)?con\s+cantidad(?:es)?\s+positivas?\b"
        )
        is not None
    ):
        state.setdefault("extra_filters", []).append("Cantidad > 0")
        state["positive_quantity_phrase"] = True

    # "Cantidad total de ventas" means the number of sales documents.
    if (
        view.consume_pattern(r"\b(?:la\s+)?cantidad\s+(?:total\s+)?de\s+ventas?\b")
        is not None
    ):
        err = set_metric("count_sales")
        if err:
            return None, tax_mode, special, err
        metric = "count_sales"

    # Count documents.
    count_doc = view.consume_pattern(
        r"\b(?:numero\s+(?:total\s+)?de|cuantos?|cuantas?)\s+documentos?"
        r"(?:\s+de\s+ventas?)?\b"
    )
    if count_doc is not None:
        err = set_metric("count_documents")
        if err:
            return None, tax_mode, special, err
        metric = "count_documents"

    # Count invoices.
    count_inv = view.consume_pattern(
        r"\b(?:numero\s+(?:total\s+)?de|cuantas?)\s+facturas?\b"
    )
    if count_inv is not None:
        err = set_metric("count_invoices")
        if err:
            return None, tax_mode, special, err
        metric = "count_invoices"

    # Count sales.
    count_sales = view.consume_pattern(
        r"\b(?:numero\s+(?:total\s+)?de|cuantas?|cuantos?)\s+ventas?\b"
    )
    if count_sales is not None:
        err = set_metric("count_sales")
        if err:
            return None, tax_mode, special, err
        metric = "count_sales"

    # Distinct customers.
    for pattern, name in (
        (
            r"\b(?:cuantos?\s+|numero\s+de\s+)?clientes?\s+distintos?\b"
            r"(?:\s+compraron)?\b",
            "customers",
        ),
        (
            r"\b(?:cuantos?\s+|numero\s+de\s+)?vendedor(?:es)?\s+distintos?\b"
            r"(?:\s+facturaron)?\b",
            "vendors_distinct",
        ),
        (
            r"\b(?:cuantas?\s+|numero\s+de\s+)?marcas?\s+distintas?\b"
            r"(?:\s+tuvieron\s+ventas?)?\b",
            "brands_distinct",
        ),
        (
            r"\b(?:cuantas?\s+|numero\s+de\s+)?subcategorias?\s+distintas?\b"
            r"(?:\s+tuvieron\s+ventas?)?\b",
            "subcategories_distinct",
        ),
        (
            r"\b(?:cuantas?\s+|numero\s+de\s+)?categorias?\s+distintas?\b"
            r"(?:\s+(?:tuvieron\s+ventas?|vendio|vendieron|vendidas?))?\b",
            "categories_distinct",
        ),
    ):
        found = view.consume_pattern(pattern)
        if found is not None:
            err = set_metric(name)
            if err:
                return None, tax_mode, special, err
            metric = name

    # Ticket average.
    if (
        view.consume_pattern(r"\b(?:por\s+)?ticket\s+promedio(?:\s+de\s+ventas?)?\b")
        is not None
    ):
        err = set_metric("ticket")
        if err:
            return None, tax_mode, special, err
        metric = "ticket"

    # Margin, profit, cost.
    if (
        view.consume_pattern(
            r"\b(?:por\s+)?(?:el\s+|la\s+)?(?:total\s+de\s+)?"
            r"margen(?:\s+bruto)?(?:\s+ponderado)?\b"
        )
        is not None
    ):
        err = set_metric("margin")
        if err:
            return None, tax_mode, special, err
        metric = "margin"
    if (
        view.consume_pattern(
            r"\b(?:por\s+)?(?:el\s+|la\s+)?(?:total\s+de\s+)?"
            r"(?:utilidad(?:\s+bruta)?|ganancias?(?:\s+(?:brutas?|totales?|netas?))?)\b"
        )
        is not None
    ):
        err = set_metric("profit")
        if err:
            return None, tax_mode, special, err
        metric = "profit"
    if (
        view.consume_pattern(
            r"\b(?:por\s+)?(?:el\s+|la\s+)?(?:total\s+de\s+)?"
            r"costos?(?:\s+de\s+ventas?)?\b"
        )
        is not None
    ):
        err = set_metric("cost")
        if err:
            return None, tax_mode, special, err
        metric = "cost"

    # Tax amount.
    tax_metric_patterns = (
        r"\b(?:por\s+)?(?:el\s+|la\s+)?(?:total\s+de\s+)?iva\s+hubo\s+en\s+las\s+ventas?\b",
        r"\b(?:por\s+)?(?:el\s+|la\s+)?(?:total\s+de\s+)?iva\s+en\s+las\s+ventas?\b",
        r"\b(?:por\s+)?(?:el\s+|la\s+)?(?:total\s+de\s+)?iva\s+de\s+las\s+ventas?\b",
        r"\b(?:por\s+)?(?:el\s+|la\s+)?(?:total\s+de\s+)?iva\s+de\s+ventas?\b",
        r"\b(?:por\s+)?(?:el\s+|la\s+)?(?:total\s+de\s+)?iva\b",
    )
    tax_found = False
    for tax_pattern in tax_metric_patterns:
        if view.consume_pattern(tax_pattern) is not None:
            tax_found = True
            break
    if tax_found:
        err = set_metric("tax")
        if err:
            return None, tax_mode, special, err
        metric = "tax"

    # Quantity / units.
    if (
        view.consume_pattern(
            r"\b(?:por\s+)?(?:la\s+)?(?:cantidad\s+de\s+productos?\s+vendidos?|"
            r"cantidad\s+(?:total\s+)?(?:neta\s+)?vendida|"
            r"cantidad(?:\s+total)?|unidad(?:es)?(?:\s+vendidas?)?)\b"
        )
        is not None
    ):
        err = set_metric("quantity")
        if err:
            return None, tax_mode, special, err
        metric = "quantity"

    # Sales.
    if (
        view.consume_pattern(
            r"\b(?:por\s+)?(?:(?:el\s+|la\s+)?(?:total|importe)\s+de\s+)?"
            r"(?:ventas?|vendimos|vendio|vendieron|facturacion|facturado)"
            r"(?:\s+(?:netas?|neto|totales?|total|brutas?|bruto))?\b"
        )
        is not None
    ):
        err = set_metric("sales")
        if err:
            return None, tax_mode, special, err
        metric = "sales"

    # "Total de costo" etc. with "total" already not consumed by a noun.
    if metric is None:
        if view.consume_pattern(r"\bcomo\s+se\s+calcula\b") is not None:
            pass

    if metric is None and state.get("rank_n") is not None:
        # "Vendedores con mejor desempeño" has no metric noun.
        metric = "sales"

    if metric is None:
        return None, tax_mode, special, "No se reconoció un cálculo financiero."

    # Validate tax-basis combinations.
    if tax_mode == "conflict":
        return None, tax_mode, special, "La pregunta mezcla IVA con y sin IVA."
    if metric == "cost" and explicit_tax:
        return None, tax_mode, special, "El costo no admite una base de IVA."
    if metric in {"profit", "margin"} and tax_mode == "con_iva" and explicit_tax:
        return None, tax_mode, special, "La utilidad o margen no admite IVA incluido."
    if (
        metric in {"quantity", "quantity_negative"}
        and tax_mode == "con_iva"
        and explicit_tax
    ):
        return None, tax_mode, special, "La cantidad no admite IVA incluido."
    if (
        metric
        in {
            "count_documents",
            "customers",
            "vendors_distinct",
            "brands_distinct",
            "subcategories_distinct",
            "categories_distinct",
        }
        and explicit_tax
    ):
        return None, tax_mode, special, "Ese conteo no admite una base de IVA."
    if metric == "tax" and explicit_tax:
        return None, tax_mode, special, "No se puede pedir IVA con una base de IVA."
    if metric == "sales" and tax_mode == "none":
        tax_mode = "con_iva"
    if metric == "ticket" and tax_mode == "none":
        tax_mode = "con_iva"
    if (
        metric in {"sales", "ticket", "count_sales", "count_invoices"}
        and tax_mode == "none"
    ):
        # counts still default to gross only when a tax phrase was stated;
        # otherwise keep none so no extra presence filter is added.
        pass
    if metric in {
        "profit",
        "margin",
        "cost",
        "quantity",
        "quantity_negative",
        "tax",
    } and tax_mode in {"sin_iva", "con_iva"}:
        # explicit sin is meaningful only for profit/margin/quantity, but
        # the SQL columns already use the required base.
        pass

    # Daily average restrictions.
    if daily_average:
        if metric not in {"sales", "cost", "profit", "tax", "quantity"}:
            return (
                None,
                tax_mode,
                special,
                "El promedio diario no está soportado para ese cálculo.",
            )
    if state.get("positive_quantity_phrase") and metric != "sales":
        return (
            None,
            tax_mode,
            special,
            "El filtro de cantidades positivas solo aplica a ventas.",
        )
    if state.get("include_returns") and not found_sales_noun:
        return None, tax_mode, special, "Indique ventas para incluir devoluciones."

    state["metric"] = metric
    state["special"] = special
    state["daily_average"] = daily_average
    state["tax_mode"] = tax_mode
    state["explicit_tax"] = explicit_tax
    if minimum_docs is not None:
        state["minimum_documents"] = minimum_docs
    return metric, tax_mode, special, None


_J3_FIXED_REPORT_RE = re.compile(
    r"\b(?:otif|pyg|puc|dian|factura\s+electronica|conversion\s+de\s+cotizaciones|"
    r"cotizacion(?:es)?\s+a\s+factura|inventario\s+critico|alta\s+rotacion|"
    r"conciliacion\s+de\s+devoluciones|devoluciones\s+erp)\b"
)


def _inject_j3_period(sql: str, start: str, end_inclusive: str) -> str:
    clause = f"v.Fecha BETWEEN '{start}' AND '{end_inclusive}'"
    if " WHERE " in sql:
        return sql.replace(" WHERE ", f" WHERE ({clause}) AND ", 1)
    if " ORDER BY " in sql:
        return sql.replace(" ORDER BY ", f" WHERE {clause} ORDER BY ", 1)
    return f"{sql} WHERE {clause}"


def _fixed_report_refusal(raw: str, *, j3: bool) -> ParseResult | None:
    if re.search(r"\botif\b", raw):
        if j3:
            message = (
                "El informe fijo de OTIF de J3System no está soportado por los "
                "cálculos revisados. Las consultas J3System soportadas son ventas "
                "por almacén con un periodo."
            )
        else:
            message = (
                "El informe fijo de OTIF no está soportado por los cálculos revisados."
            )
        return ParseResult(None, "unsupported", message)
    if _J3_FIXED_REPORT_RE.search(raw):
        if j3:
            message = (
                "Los informes fijos de J3System no se ejecutan; indique una consulta "
                "de ventas por almacén con periodo."
            )
        else:
            message = (
                "Los informes fijos no se ejecutan; indique un periodo y una métrica "
                "soportadas."
            )
        return ParseResult(None, "unsupported", message)
    return None


def _parse_j3_question(question: str, raw: str, tokens: list[str]) -> ParseResult:
    refusal = _fixed_report_refusal(raw, j3=True)
    if refusal is not None:
        return refusal
    view = _TokenView(tokens)
    periods, _monthly, period_error = _consume_periods(view)
    if period_error:
        return ParseResult(None, "unsupported", period_error)
    if not periods:
        return ParseResult(
            None,
            "ambiguous",
            "Indique un periodo cerrado para la consulta J3System.",
        )
    if len(periods) != 1:
        return ParseResult(
            None, "unsupported", "La consulta J3System requiere un solo periodo."
        )
    period = periods[0]
    end_inclusive = (date.fromisoformat(period.end) - timedelta(days=1)).isoformat()
    try:
        from business_analyzer.core.j3system_sales_warehouse import (
            WAREHOUSE_CODES,
            build_one_warehouse_per_sale_for_period_sql,
            build_sales_warehouse_detail_sql,
            build_warehouse_breakdown_for_period_sql,
        )
    except Exception:  # noqa: BLE001
        return ParseResult(
            None, "unsupported", "El módulo de almacenes J3System no está disponible."
        )

    top_match = re.search(r"\btop\s+(\d{1,3})\b", raw)
    top_n = int(top_match.group(1)) if top_match else 20
    sql: str | None = None
    if re.search(r"\b(?:un|el)\s+almacen\s+por\s+venta\b|sin\s+duplicar\s+lineas", raw):
        sql = build_one_warehouse_per_sale_for_period_sql(
            period.start, end_inclusive, top_n=top_n
        )
    elif re.search(r"\b(?:agrupad[oa]s?\s+por\s+bodega|ventas?\s+por\s+bodega)\b", raw):
        sql = build_warehouse_breakdown_for_period_sql(period.start, end_inclusive)
    else:
        code_match = re.search(r"\b(?:almacen|bodega)\s+([a-z0-9.]+)\b", raw)
        if code_match and code_match.group(1).upper() in WAREHOUSE_CODES:
            code = code_match.group(1).upper()
            sql = build_sales_warehouse_detail_sql(top_n=top_n, warehouse_code=code)
        elif re.search(
            r"\b(?:listar\s+ventas|de\s+que\s+bodega|salo\s+cada\s+factura|"
            r"codigos?\s+de\s+almacen)\b",
            raw,
        ):
            sql = build_sales_warehouse_detail_sql(top_n=top_n)
        elif code_match and re.search(r"\balmacen\b", raw):
            return ParseResult(
                None,
                "unsupported",
                "El código de almacén J3System no está soportado.",
            )
    if sql is None:
        return ParseResult(
            None,
            "unsupported",
            "La consulta J3System no está soportada por los cálculos revisados.",
        )
    if " BETWEEN " not in sql:
        sql = _inject_j3_period(sql, period.start, end_inclusive)
    plan = QueryPlan(
        raw=raw,
        metric="j3",
        tax_mode="none",
        periods=tuple(periods),
        special="j3_warehouse",
        sql_override=sql,
    )
    return ParseResult(plan)


def _parse_question(question: str) -> ParseResult:
    raw = _fold(question)
    tokens = raw.split()
    if not tokens:
        return ParseResult(None, "ambiguous", "Escribe una pregunta de negocio.")
    if re.search(r"\bj3\s*system\b", raw):
        return _parse_j3_question(question, raw, tokens)
    refusal = _fixed_report_refusal(raw, j3=False)
    if refusal is not None:
        return refusal
    view = _TokenView(tokens)
    state: dict[str, Any] = {
        "extra_filters": [],
        "grouping": None,
        "monthly": False,
        "explicit_tax": False,
        "tax_mode": "none",
    }
    # "por favor" is polite filler, not a grouping or metric.
    view.consume_all(r"\bpor\s+favor\b")

    # Tax basis phrases.
    tax_matches = view.consume_all(r"\b(?:sin|con)\s+iva\b")
    if tax_matches:
        kinds = {m.group(0).split()[0] for m in tax_matches}
        if len(kinds) > 1:
            return ParseResult(
                None, "unsupported", "La pregunta mezcla IVA con y sin IVA."
            )
        state["explicit_tax"] = True
        state["tax_mode"] = "sin_iva" if "sin" in kinds else "con_iva"

    # "solo de Calle 5" is an explicit filter restriction; unsupported
    # targets such as "solo de clientes" still leave an unconsumed word.
    view.consume_all(r"\bsolo(?:mente)?\s+(?:de|del)\b")

    # Periods.
    periods, monthly_period, period_error = _consume_periods(view)
    if period_error:
        return ParseResult(None, "unsupported", period_error)
    state["monthly_cue"] = monthly_period

    # Credit/cash phrase must be captured before "vs" is treated as a
    # period/branch comparison marker.
    credit_found = view.find(
        r"\b(?:a\s+|al\s+)?credito\s+(?:vs|versus|frente\s+a|contra)?\s*(?:el\s+)?contado\b"
    )
    if credit_found is not None:
        view.consume(credit_found[0])
        state["grouping"] = "credit_cash"

    # Comparison markers.
    comparison_matches = view.consume_all(
        r"\b(?:compara|comparar|comparacion|comparaciones|comparadas?|comparado|contra|versus|vs|frente)\b"
    )
    cues = [
        match.group(0)
        for match in comparison_matches
        if match.group(0)
        in {
            "compara",
            "comparar",
            "comparacion",
            "comparaciones",
            "comparadas",
            "comparada",
            "comparado",
        }
    ]
    operators = [
        match.group(0)
        for match in comparison_matches
        if match.group(0) in {"contra", "versus", "vs", "frente"}
    ]
    if len(cues) > 1 or len(operators) > 1:
        return ParseResult(None, "unsupported", "La pregunta repite una comparación.")
    comparison_cue = bool(comparison_matches)
    state["comparison_operator"] = bool(operators)

    # Returns inclusion/exclusion and category informed phrases.
    while view.consume_pattern(r"\bsin\s+devolucion(?:es)?\b") is not None:
        state["exclude_returns"] = True
    while (
        view.consume_pattern(
            r"\b(?:con|incluyendo)\s+(?:las\s+|los\s+)?devolucion(?:es)?\b"
        )
        is not None
    ):
        state["include_returns"] = True
    while view.consume_pattern(r"\bsin\s+categoria\s+informada\b") is not None:
        state["extra_filters"].append("NULLIF(LTRIM(RTRIM(categoria)), '') IS NULL")
    while view.consume_pattern(r"\bcon\s+categoria\s+informada\b") is not None:
        state["extra_filters"].append("NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL")

    # Branch filters/comparison.
    branch_filters, branch_comparison, branch_error = _consume_branch_phrases(
        view, tokens, comparison_cue
    )
    if branch_error:
        return ParseResult(None, "unsupported", branch_error)
    state["branch_comparison"] = branch_comparison

    # Filters.
    filters, filter_error = _parse_filters(view, tokens, state)
    if filter_error:
        return ParseResult(None, "unsupported", filter_error)
    filters = branch_filters + filters
    state["filters"] = filters

    # Rank before grouping so that "Top 5 marcas por ventas" consumes its
    # dimension and does not become a group-by.
    _, rank_error = _parse_rank(view, tokens, state)
    if rank_error:
        return ParseResult(None, "unsupported", rank_error)

    _, group_error = _parse_grouping(view, tokens, state)
    if group_error:
        return ParseResult(None, "unsupported", group_error)
    if (
        state.get("grouping") is None
        and len(periods) == 1
        and periods[0].kind == "last_days"
    ):
        state["grouping"] = "day"

    # Weekday name filter.
    for weekday, index in _WEEKDAYS.items():
        while True:
            found = view.consume_pattern(rf"\b{weekday}\b")
            if found is None:
                break
            if any(f.kind == "weekday" for f in state["filters"]):
                return ParseResult(None, "unsupported", "Día de la semana repetido.")
            state["filters"].append(PlanFilter("weekday", str(index)))

    metric, tax_mode, special, metric_error = _parse_metric(view, tokens, state)
    if metric_error:
        return ParseResult(None, "unsupported", metric_error)
    if metric is None:
        return ParseResult(None, "ambiguous", "No se reconoció un cálculo soportado.")

    # Check if "total" etc. remain when a compound phrase was not recognized.
    unused = [token for token in view.unused_tokens() if token not in _FILLER]
    if unused:
        # Give explicit ambiguous guidance for unsupported averages/minmax,
        # which are common clarification questions.
        if set(unused) & {
            "promedio",
            "media",
            "minimo",
            "minima",
            "maximo",
            "maxima",
            "mediana",
            "percentil",
        }:
            return ParseResult(
                None,
                "ambiguous",
                "Indique si el promedio o extremo es por día, por documento o por línea.",
            )
        return ParseResult(
            None,
            "unsupported",
            f"No se reconoció «{unused[0]}» en la consulta. Reformule con un cálculo y una agrupación soportados.",
        )

    if not periods:
        return ParseResult(
            None,
            "ambiguous",
            "Indique un periodo cerrado (mes, año, rango, «este mes», «este año» o «últimos N días») para responder la consulta.",
        )
    if len(periods) > 2:
        return ParseResult(None, "unsupported", "Solo se permiten uno o dos periodos.")
    comparison: str | None
    if len(periods) == 2:
        if not comparison_cue or branch_comparison:
            return ParseResult(
                None, "unsupported", "Dos periodos requieren una comparación explícita."
            )
        comparison = "period"
    else:
        comparison = "branches" if branch_comparison else None
        if branch_comparison is not None and state.get("comparison_operator"):
            return ParseResult(
                None,
                "unsupported",
                "La comparación de sucursales no admite contra/versus sin dos periodos.",
            )
        if comparison_cue and branch_comparison is None:
            grouping = state.get("grouping")
            if grouping == "credit_cash":
                return ParseResult(
                    None,
                    "unsupported",
                    "La comparación de crédito/contado no admite otro operador de comparación.",
                )
            if grouping == "document_type" and state.get("comparison_operator"):
                return ParseResult(
                    None, "unsupported", "El tipo de documento no admite contra/versus."
                )
            if grouping not in {"document_type", "credit_cash"}:
                return ParseResult(
                    None,
                    "unsupported",
                    "La comparación solicitada no tiene dos periodos ni dos sucursales.",
                )

    grouping = state.get("grouping")
    monthly = bool(state.get("monthly"))
    if grouping == "month":
        monthly = True
    if monthly and len(periods) == 1:
        period = periods[0]
        if period.kind == "month":
            return ParseResult(
                None,
                "ambiguous",
                "La agrupación por mes requiere un rango de más de un mes.",
            )
        if period.kind in {"range", "day"}:
            start_d = date.fromisoformat(period.start)
            end_d = date.fromisoformat(period.end) - timedelta(days=1)
            if (start_d.year, start_d.month) == (end_d.year, end_d.month):
                return ParseResult(
                    None,
                    "ambiguous",
                    "La agrupación por mes requiere un rango de más de un mes.",
                )
    if state.get("daily_average"):
        if grouping != "month" or not monthly:
            return ParseResult(
                None,
                "ambiguous",
                "El promedio diario requiere una agrupación mensual con un periodo de varios meses.",
            )
        if metric not in {"sales", "cost", "profit", "tax", "quantity"}:
            return ParseResult(
                None,
                "unsupported",
                "El promedio diario no está soportado para ese cálculo.",
            )
    if comparison is not None and state.get("daily_average"):
        return ParseResult(
            None,
            "unsupported",
            "El promedio diario no se puede combinar con una comparación.",
        )
    if comparison == "period" and grouping == "day":
        return ParseResult(
            None,
            "ambiguous",
            "La comparación por día requiere una alineación explícita entre "
            "periodos. Indique si desea comparar por número de día del mes o "
            "consultar cada periodo por separado.",
        )
    if comparison == "period" and grouping == "month":
        return ParseResult(
            None,
            "ambiguous",
            "Agrupar una comparación de periodos por mes no define una "
            "comparación homogénea. Indique los meses o compare cada periodo por separado.",
        )
    if comparison is not None and grouping == "document_type":
        return ParseResult(
            None,
            "unsupported",
            "El tipo de documento no se puede combinar con una comparación.",
        )
    if comparison == "branches" and grouping == "branch":
        return ParseResult(
            None,
            "unsupported",
            "La agrupación por sucursal es redundante en una comparación de sucursales.",
        )
    rank_n = state.get("rank_n")
    if rank_n is not None:
        if state.get("grouping") not in _RANK_DIMS:
            return ParseResult(
                None, "unsupported", "La dimensión de ranking no está soportada."
            )
        if comparison is not None:
            return ParseResult(
                None,
                "unsupported",
                "Un ranking no se puede combinar con comparación o varios periodos.",
            )
    if special == "frequent_customers" and state.get("minimum_documents") is None:
        return ParseResult(
            None, "unsupported", "Indique el número mínimo de documentos."
        )

    if comparison == "period":
        if periods[0].kind != periods[1].kind:
            return ParseResult(
                None,
                "ambiguous",
                "Los periodos comparados deben tener la misma granularidad "
                "(por ejemplo, mes contra mes o año contra año).",
            )
        if metric not in {
            "sales",
            "cost",
            "profit",
            "tax",
            "quantity",
            "margin",
            "ticket",
            "returns",
            "count_documents",
            "count_invoices",
            "count_sales",
            "customers",
        }:
            return ParseResult(
                None,
                "unsupported",
                "Esa métrica no está soportada en comparación de periodos.",
            )
    if comparison == "branches":
        if branch_comparison is None:
            return ParseResult(
                None, "unsupported", "Faltan las dos sucursales a comparar."
            )
        if metric not in {
            "sales",
            "cost",
            "profit",
            "tax",
            "quantity",
            "margin",
            "ticket",
            "returns",
            "count_documents",
            "count_invoices",
            "count_sales",
            "customers",
        }:
            return ParseResult(
                None,
                "unsupported",
                "Esa métrica no está soportada en comparación de sucursales.",
            )

    for expression in state.get("extra_filters", []):
        state["filters"].append(PlanFilter("sql", expression))
    if state.get("exclude_returns"):
        state["filters"].append(PlanFilter("sql", "Cantidad >= 0"))
    if state.get("grouping") == "document_type" and (
        state["filters"] or metric != "sales"
    ):
        return ParseResult(
            None,
            "unsupported",
            "El tipo de documento no admite filtros adicionales ni otro cálculo.",
        )
    # Branch filters and branch comparison are mutually exclusive.
    branch_filter_items = [
        f for f in state["filters"] if f.kind in {"branch", "branch_in"}
    ]
    if state.get("branch_comparison") is None and len(branch_filter_items) > 1:
        return ParseResult(None, "unsupported", "Hay más de un filtro de sucursal.")

    plan = QueryPlan(
        raw=raw,
        metric=metric,
        tax_mode=tax_mode or "none",
        periods=tuple(periods),
        comparison=comparison,
        grouping=state.get("grouping"),
        filters=tuple(state["filters"]),
        rank_n=rank_n,
        rank_direction=state.get("rank_direction", "DESC"),
        rank_default_size=bool(state.get("rank_default_size")),
        special=special,
        daily_average=bool(state.get("daily_average")),
        monthly=monthly,
        branch_comparison=state.get("branch_comparison"),
        minimum_documents=state.get("minimum_documents"),
        explicit_tax=bool(state.get("explicit_tax")),
    )
    return ParseResult(plan)


def build_query_plan(question: str) -> QueryPlan | None:
    return _parse_question(question).plan


def question_has_closed_period(question: str) -> bool:
    """Return whether the deterministic parser finds a valid closed period."""
    raw = _fold(question or "")
    if not raw:
        return False
    view = _TokenView(raw.split())
    periods, _monthly, error = _consume_periods(view)
    return error is None and bool(periods)


def _required_features(plan: QueryPlan) -> frozenset[str]:
    """Every populated plan field must be consumed by the chosen renderer."""
    required: set[str] = {f"metric:{plan.metric}"}
    if plan.tax_mode and plan.tax_mode != "none":
        required.add(f"tax:{plan.tax_mode}")
    for index, _period in enumerate(plan.periods):
        required.add(f"period:{index}")
    if plan.comparison:
        required.add(f"comparison:{plan.comparison}")
    if plan.grouping:
        required.add(f"grouping:{plan.grouping}")
    for index, item in enumerate(plan.filters):
        required.add(f"filter:{index}:{item.kind}")
    if plan.rank_n is not None:
        required.add("rank:size")
        required.add("rank:direction")
    if plan.branch_comparison is not None:
        required.add("branches:a")
        required.add("branches:b")
    if plan.daily_average:
        required.add("daily_average")
    if plan.monthly:
        required.add("monthly")
    if plan.special:
        required.add(f"special:{plan.special}")
    if plan.minimum_documents is not None:
        required.add("minimum_documents")
    if plan.sql_override:
        required.add("sql_override")
    return frozenset(required)


def _finalize_rendered(
    plan: QueryPlan,
    renderer: str,
    sql: str,
    consumed: set[str],
    *,
    result_schema: tuple[str, ...] = (),
    grouping_keys: tuple[str, ...] = (),
    comparison_labels: tuple[str, ...] = (),
) -> RenderedQuery | None:
    missing = _required_features(plan) - consumed
    if missing:
        return None
    return RenderedQuery(
        sql=sql,
        renderer=renderer,
        consumed_features=frozenset(consumed),
        result_schema=result_schema,
        grouping_keys=grouping_keys,
        comparison_labels=comparison_labels,
    )


def _where_checked(
    plan: QueryPlan,
    consumed: set[str],
    *,
    columns_extra: list[str] | None = None,
    periods: tuple[PeriodWindow, ...] | None = None,
    branch_comparison: tuple[str, str] | None = None,
) -> str | None:
    use_periods = periods if periods is not None else plan.periods
    if not use_periods:
        return None
    date_parts = [
        f"(Fecha >= '{period.start}' AND Fecha < '{period.end}')"
        for period in use_periods
    ]
    for index, period in enumerate(plan.periods):
        if period in use_periods:
            consumed.add(f"period:{index}")
    parts = ["(" + " OR ".join(date_parts) + ")"]
    if branch_comparison is not None:
        if len(branch_comparison) != 2 or branch_comparison[0] == branch_comparison[1]:
            return None
        codes = ", ".join(f"'{code}'" for code in branch_comparison)
        parts.append(f"DocumentosCodigo IN ({codes})")
        consumed.add("branches:a")
        consumed.add("branches:b")
    for index, item in enumerate(plan.filters):
        if branch_comparison is not None and item.kind in {"branch", "branch_in"}:
            return None
        if item.kind == "branch":
            operator = "<>" if item.negative else "="
            parts.append(f"DocumentosCodigo {operator} '{item.value}'")
        elif item.kind == "branch_in":
            codes = ", ".join(f"'{code}'" for code in item.value.split(","))
            parts.append(f"DocumentosCodigo IN ({codes})")
        elif item.kind == "brand":
            operator = "<>" if item.negative else "="
            parts.append(f"UPPER(LTRIM(RTRIM(marca))) {operator} '{item.value}'")
        elif item.kind == "supplier":
            operator = "<>" if item.negative else "="
            parts.append(
                f"UPPER(LTRIM(RTRIM(COALESCE(proveedor, '')))) {operator} '{item.value}'"
            )
        elif item.kind == "category":
            operator = "<>" if item.negative else "="
            parts.append(
                f"UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) {operator} '{item.value}'"
            )
        elif item.kind == "product":
            operator = "<>" if item.negative else "="
            parts.append(f"ArticulosCodigo {operator} '{item.value}'")
        elif item.kind == "vendor_code":
            parts.append(f"vendedor_codigo = '{item.value}'")
        elif item.kind == "vendor_name":
            parts.append(
                f"UPPER(LTRIM(RTRIM(COALESCE(VendedorFactura, '')))) = '{item.value}'"
            )
        elif item.kind == "warehouse":
            operator = "<>" if item.negative else "="
            parts.append(f"AlmacenCodigo {operator} '{item.value}'")
        elif item.kind == "weekday":
            parts.append(f"{_WEEKDAY_INDEX} = {item.value}")
        elif item.kind == "category_informed":
            operator = "IS NULL" if item.negative else "IS NOT NULL"
            parts.append(f"NULLIF(LTRIM(RTRIM(categoria)), '') {operator}")
        elif item.kind == "sql":
            if not item.value:
                return None
            parts.append(item.value)
        else:
            return None
        consumed.add(f"filter:{index}:{item.kind}")
    if plan.metric == "count_documents":
        parts.append("NumeroDocumento IS NOT NULL")
    if plan.metric in {"count_invoices", "count_sales", "ticket"}:
        parts.append(f"DocumentosCodigo IN ({commercial_invoice_sql_in_list()})")
        parts.append("NumeroDocumento IS NOT NULL")
    if plan.metric in {"customers", "frequent_customers", "anonymous_customers"}:
        parts.append("TercerosID IS NOT NULL")
    if plan.metric == "vendors_distinct":
        parts.append(
            "NULLIF(LTRIM(RTRIM(CONVERT(varchar(40), vendedor_codigo))), '') IS NOT NULL"
        )
    if plan.metric == "brands_distinct":
        parts.append("NULLIF(LTRIM(RTRIM(marca)), '') IS NOT NULL")
    if plan.metric == "categories_distinct":
        parts.append("NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL")
    if plan.metric == "subcategories_distinct":
        parts.append("NULLIF(LTRIM(RTRIM(subcategoria)), '') IS NOT NULL")
    if plan.metric in {"count_sales", "count_invoices"} and plan.tax_mode in {
        "sin_iva",
        "con_iva",
    }:
        column = "TotalSinIva" if plan.tax_mode == "sin_iva" else "TotalMasIva"
        parts.append(f"{column} IS NOT NULL")
    if plan.metric == "count_documents" and plan.tax_mode in {"sin_iva", "con_iva"}:
        return None
    if plan.metric in {"returns", "returns_value"}:
        parts.append("Cantidad < 0")
    if plan.metric in {"count_negative_lines", "count_negative_documents"}:
        parts.append("Cantidad < 0")
    if plan.metric == "quantity_negative":
        parts.append("Cantidad < 0")
    if plan.metric == "special" and plan.special == "frequent_customers":
        parts.append("NumeroDocumento IS NOT NULL")
    extra = list(columns_extra or [])
    parts.extend(extra)
    parts.append(f"DocumentosCodigo NOT IN ({excluded_document_sql_in_list()})")
    return " AND ".join(parts)


def _where(
    plan: QueryPlan,
    *,
    columns_extra: list[str] | None = None,
    periods: tuple[PeriodWindow, ...] | None = None,
    branch_comparison: tuple[str, str] | None = None,
) -> str | None:
    """Compatibility wrapper: builds WHERE only if all fields are supported."""
    return _where_checked(
        plan,
        set(),
        columns_extra=columns_extra,
        periods=periods,
        branch_comparison=branch_comparison,
    )


def _mark_metric(plan: QueryPlan, consumed: set[str]) -> None:
    consumed.add(f"metric:{plan.metric}")
    if plan.tax_mode != "none":
        consumed.add(f"tax:{plan.tax_mode}")


def _consume_metric_expression(plan: QueryPlan, consumed: set[str]) -> str | None:
    metric = plan.metric
    tax = plan.tax_mode
    if metric == "sales":
        if tax not in {"sin_iva", "con_iva"}:
            return None
        column = "TotalSinIva" if tax == "sin_iva" else "TotalMasIva"
        _mark_metric(plan, consumed)
        return f"CAST(SUM({column}) AS decimal(18, 2))"
    if metric == "cost":
        if tax != "none":
            return None
        _mark_metric(plan, consumed)
        return "CAST(SUM(ValorCosto) AS decimal(18, 2))"
    if metric == "profit":
        if tax not in {"none", "sin_iva"}:
            return None
        _mark_metric(plan, consumed)
        return "CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2))"
    if metric == "tax":
        if tax != "none":
            return None
        _mark_metric(plan, consumed)
        return "CAST(SUM((TotalMasIva - TotalSinIva)) AS decimal(18, 2))"
    if metric == "quantity":
        if tax not in {"none", "sin_iva"}:
            return None
        _mark_metric(plan, consumed)
        return "CAST(SUM(Cantidad) AS decimal(18, 2))"
    if metric == "quantity_negative":
        if tax not in {"none", "sin_iva"}:
            return None
        _mark_metric(plan, consumed)
        return (
            "CAST(SUM(CASE WHEN Cantidad < 0 THEN Cantidad ELSE 0 END) "
            "AS decimal(18, 2))"
        )
    if metric == "margin":
        if tax not in {"none", "sin_iva"}:
            return None
        _mark_metric(plan, consumed)
        return (
            "CAST(SUM(TotalSinIva - ValorCosto) / NULLIF(SUM(TotalSinIva), 0) "
            "AS decimal(18, 6))"
        )
    if metric == "ticket":
        if tax not in {"sin_iva", "con_iva"}:
            return None
        column = "TotalSinIva" if tax == "sin_iva" else "TotalMasIva"
        _mark_metric(plan, consumed)
        return f"CAST(SUM({column}) / NULLIF({_DOCS}, 0) AS decimal(18, 2))"
    if metric == "returns":
        if tax not in {"none", "sin_iva", "con_iva"}:
            return None
        column = "TotalSinIva" if tax != "con_iva" else "TotalMasIva"
        _mark_metric(plan, consumed)
        return (
            f"CAST(SUM(CASE WHEN Cantidad < 0 THEN {column} ELSE 0 END) "
            "AS decimal(18, 2))"
        )
    if metric == "count_documents":
        if tax != "none":
            return None
        _mark_metric(plan, consumed)
        return _DOCS
    if metric in {"count_invoices", "count_sales"}:
        if tax not in {"none", "sin_iva", "con_iva"}:
            return None
        _mark_metric(plan, consumed)
        return _DOCS
    if metric == "customers":
        if tax != "none":
            return None
        _mark_metric(plan, consumed)
        return "COUNT(DISTINCT TercerosID)"
    if metric == "vendors_distinct":
        if tax != "none":
            return None
        _mark_metric(plan, consumed)
        return "COUNT(DISTINCT vendedor_codigo)"
    if metric == "brands_distinct":
        if tax != "none":
            return None
        _mark_metric(plan, consumed)
        return "COUNT(DISTINCT UPPER(LTRIM(RTRIM(marca))))"
    if metric == "categories_distinct":
        if tax != "none":
            return None
        _mark_metric(plan, consumed)
        return "COUNT(DISTINCT UPPER(LTRIM(RTRIM(categoria))))"
    if metric == "subcategories_distinct":
        if tax != "none":
            return None
        _mark_metric(plan, consumed)
        return "COUNT(DISTINCT UPPER(LTRIM(RTRIM(subcategoria))))"
    if metric == "count_negative_documents":
        if tax != "none":
            return None
        _mark_metric(plan, consumed)
        return _DOCS_PLAIN
    if metric == "count_negative_lines":
        if tax != "none":
            return None
        _mark_metric(plan, consumed)
        return "COUNT(*)"
    return None


def _consume_metric_column(plan: QueryPlan, consumed: set[str]) -> str | None:
    metric = plan.metric
    tax = plan.tax_mode
    if metric == "sales":
        if tax not in {"sin_iva", "con_iva"}:
            return None
        column = "TotalSinIva" if tax == "sin_iva" else "TotalMasIva"
    elif metric == "cost":
        if tax != "none":
            return None
        column = "ValorCosto"
    elif metric == "profit":
        if tax not in {"none", "sin_iva"}:
            return None
        column = "(TotalSinIva - ValorCosto)"
    elif metric == "tax":
        if tax != "none":
            return None
        column = "(TotalMasIva - TotalSinIva)"
    elif metric == "quantity":
        if tax not in {"none", "sin_iva"}:
            return None
        column = "Cantidad"
    elif metric == "quantity_negative":
        if tax not in {"none", "sin_iva"}:
            return None
        column = "CASE WHEN Cantidad < 0 THEN Cantidad ELSE 0 END"
    elif metric == "returns":
        if tax not in {"none", "sin_iva", "con_iva"}:
            return None
        column = "TotalSinIva" if tax != "con_iva" else "TotalMasIva"
    else:
        return None
    _mark_metric(plan, consumed)
    return column


def _metric_expression(plan: QueryPlan) -> str | None:
    return _consume_metric_expression(plan, set())


def _metric_column(plan: QueryPlan) -> str | None:
    return _consume_metric_column(plan, set())


def _render_document_type(plan: QueryPlan, consumed: set[str]) -> RenderedQuery | None:
    if (
        plan.grouping != "document_type"
        or plan.comparison is not None
        or len(plan.periods) != 1
        or plan.rank_n is not None
        or plan.daily_average
        or plan.monthly
        or plan.special is not None
        or plan.sql_override
        or plan.branch_comparison is not None
        or plan.minimum_documents is not None
        or plan.filters
        or plan.metric != "sales"
        or plan.tax_mode not in {"sin_iva", "con_iva"}
    ):
        return None
    period = plan.periods[0]
    consumed.update(
        {
            f"metric:{plan.metric}",
            f"tax:{plan.tax_mode}",
            "grouping:document_type",
            "period:0",
        }
    )
    where = (
        "DocumentosCodigo IN ('FED', 'FEF', 'FET') "
        f"AND Fecha >= '{period.start}' AND Fecha < '{period.end}' "
        f"AND DocumentosCodigo NOT IN ({excluded_document_sql_in_list()})"
    )
    description = (
        "CASE WHEN DocumentosCodigo = 'FED' THEN 'Factura Almacén' "
        "WHEN DocumentosCodigo = 'FEF' THEN 'Factura Florencia (Sika Center)' "
        "WHEN DocumentosCodigo = 'FET' THEN 'Factura Calle 5' "
        "ELSE DocumentosCodigo END"
    )
    sql = (
        "SELECT DocumentosCodigo AS Tipo_Documento, "
        f"{description} AS Descripcion, "
        "COUNT(*) AS Numero_Documentos, "
        "SUM(ImporteFactura) AS Ventas_Total, "
        "SUM(GananciaFactura) AS Ganancia_Total, "
        "AVG(CAST(ImporteFactura AS DECIMAL(28, 4))) AS Promedio_Por_Documento "
        "FROM (SELECT DocumentosCodigo, NumeroDocumento, "
        f"SUM({'TotalSinIva' if plan.tax_mode == 'sin_iva' else 'TotalMasIva'}) AS ImporteFactura, "
        "SUM(TotalSinIva - ValorCosto) AS GananciaFactura "
        f"FROM banco_datos WHERE {where} "
        "GROUP BY DocumentosCodigo, NumeroDocumento) AS Facturas "
        "GROUP BY DocumentosCodigo ORDER BY Ventas_Total DESC"
    )
    return _finalize_rendered(
        plan,
        "document_type",
        sql,
        consumed,
        result_schema=(
            "Tipo_Documento",
            "Descripcion",
            "Numero_Documentos",
            "Ventas_Total",
            "Ganancia_Total",
            "Promedio_Por_Documento",
        ),
        grouping_keys=("document_type",),
    )


def _render_special(plan: QueryPlan, consumed: set[str]) -> RenderedQuery | None:
    allowed_specials = {
        "branch_members",
        "anonymous_customers",
        "negative_profit_products",
        "frequent_customers",
    }
    if (
        plan.metric != "special"
        or plan.special not in allowed_specials
        or plan.tax_mode != "none"
        or plan.comparison is not None
        or plan.grouping is not None
        or plan.rank_n is not None
        or plan.daily_average
        or plan.monthly
        or plan.branch_comparison is not None
        or plan.sql_override
    ):
        return None
    if plan.special == "frequent_customers":
        if plan.minimum_documents is None or not 1 <= plan.minimum_documents <= 20:
            return None
    elif plan.minimum_documents is not None:
        return None
    where = _where_checked(plan, consumed)
    if where is None:
        return None
    consumed.add("metric:special")
    consumed.add(f"special:{plan.special}")
    schema: tuple[str, ...] = ("valor",)
    if plan.special == "branch_members":
        sql = (
            f"SELECT DISTINCT DocumentosCodigo AS clave FROM banco_datos WHERE {where}"
        )
        schema = ("clave",)
    elif plan.special == "anonymous_customers":
        sql = (
            "SELECT DISTINCT CONVERT(varchar(64), "
            "HASHBYTES('SHA2_256', CAST(TercerosID AS varchar(64))), 2) AS clave "
            f"FROM banco_datos WHERE {where}"
        )
        schema = ("clave",)
    elif plan.special == "negative_profit_products":
        sql = (
            "SELECT COUNT(*) AS valor FROM (SELECT ArticulosCodigo "
            f"FROM banco_datos WHERE {where} GROUP BY ArticulosCodigo "
            "HAVING SUM(TotalSinIva - ValorCosto) < 0) negativos"
        )
    else:
        minimum = int(plan.minimum_documents or 0)
        consumed.add("minimum_documents")
        sql = (
            "SELECT COUNT(*) AS valor FROM (SELECT TercerosID "
            f"FROM banco_datos WHERE {where} GROUP BY TercerosID "
            "HAVING COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', "
            f"NumeroDocumento)) >= {minimum}) frecuentes"
        )
    return _finalize_rendered(
        plan,
        "special",
        sql,
        consumed,
        result_schema=schema,
    )


def _consume_comparison_count(
    plan: QueryPlan, consumed: set[str], condition: str
) -> str | None:
    metric = plan.metric
    tax = plan.tax_mode
    if metric == "customers":
        if tax != "none":
            return None
        consumed.add("metric:customers")
        return f"COUNT(DISTINCT CASE WHEN {condition} THEN TercerosID END)"
    if metric in {"count_documents", "count_invoices", "count_sales"}:
        if metric == "count_documents" and tax != "none":
            return None
        if metric != "count_documents" and tax not in {
            "none",
            "sin_iva",
            "con_iva",
        }:
            return None
        consumed.add(f"metric:{metric}")
        if tax != "none":
            consumed.add(f"tax:{tax}")
        return (
            "COUNT(DISTINCT CASE WHEN ("
            f"{condition}) AND NumeroDocumento IS NOT NULL "
            "THEN CONCAT(DocumentosCodigo, ':', NumeroDocumento) END)"
        )
    return None


def _consume_ratio_comparison_side(
    plan: QueryPlan, consumed: set[str], condition: str
) -> str | None:
    metric = plan.metric
    tax = plan.tax_mode
    if metric == "margin":
        if tax not in {"none", "sin_iva"}:
            return None
        _mark_metric(plan, consumed)
        return (
            "CAST(SUM(CASE WHEN "
            f"{condition} THEN TotalSinIva - ValorCosto ELSE 0 END) / "
            "NULLIF(SUM(CASE WHEN "
            f"{condition} THEN TotalSinIva ELSE 0 END), 0) AS decimal(18, 6))"
        )
    if metric == "ticket":
        if tax not in {"sin_iva", "con_iva"}:
            return None
        column = "TotalSinIva" if tax == "sin_iva" else "TotalMasIva"
        _mark_metric(plan, consumed)
        return (
            "CAST(SUM(CASE WHEN "
            f"{condition} THEN {column} ELSE 0 END) / "
            "NULLIF(COUNT(DISTINCT CASE WHEN ("
            f"{condition}) AND NumeroDocumento IS NOT NULL "
            "THEN CONCAT(DocumentosCodigo, ':', NumeroDocumento) END), 0) "
            "AS decimal(18, 2))"
        )
    return None


def _consume_comparison_side(
    plan: QueryPlan, consumed: set[str], condition: str, *, else_zero: bool
) -> str | None:
    ratio = _consume_ratio_comparison_side(plan, consumed, condition)
    if ratio is not None:
        return ratio
    count_expr = _consume_comparison_count(plan, consumed, condition)
    if count_expr is not None:
        return count_expr
    column = _consume_metric_column(plan, consumed)
    if column is None:
        return None
    if else_zero:
        return (
            f"CAST(SUM(CASE WHEN {condition} THEN {column} ELSE 0 END) "
            "AS decimal(18, 2))"
        )
    return f"CAST(SUM(CASE WHEN {condition} THEN {column} END) AS decimal(18, 2))"


def _render_grouped_comparison(
    plan: QueryPlan, consumed: set[str], where: str, *, mode: str
) -> RenderedQuery | None:
    dim = plan.grouping
    if dim is None:
        return None
    if mode == "period" and dim in {"day", "month", "document_type"}:
        return None
    if mode == "branches" and dim in {"branch", "document_type"}:
        return None
    dimension = _dimension_sql(plan, ranking=False)
    if dimension is None:
        return None
    consumed.add(f"grouping:{dim}")
    if dim == "month" and plan.monthly:
        consumed.add("monthly")
    key_sql, group_sql, _not_null = dimension
    if mode == "period":
        left, right = plan.periods
        left_condition = f"(Fecha >= '{left.start}' AND Fecha < '{left.end}')"
        right_condition = f"(Fecha >= '{right.start}' AND Fecha < '{right.end}')"
        labels = (left.label, right.label)
        renderer = "grouped_period_comparison"
    else:
        if plan.branch_comparison is None:
            return None
        first, second = plan.branch_comparison
        if first == second:
            return None
        left_condition = f"DocumentosCodigo = '{first}'"
        right_condition = f"DocumentosCodigo = '{second}'"
        labels = (first, second)
        renderer = "grouped_branch_comparison"
        consumed.add("branches:a")
        consumed.add("branches:b")
    left_expr = _consume_comparison_side(plan, consumed, left_condition, else_zero=True)
    right_expr = _consume_comparison_side(
        plan, consumed, right_condition, else_zero=True
    )
    if left_expr is None or right_expr is None:
        return None
    columns = [key_sql]
    schema = ["clave"]
    name_sql = _name_column(dim)
    if name_sql:
        columns.append(name_sql)
        schema.append("nombre")
    columns.extend([f"{left_expr} AS valor_a", f"{right_expr} AS valor_b"])
    schema.extend(["valor_a", "valor_b"])
    order_sql = group_sql
    if dim == "month":
        order_sql = "MONTH(Fecha)"
    sql = (
        f"SELECT {', '.join(columns)} FROM banco_datos WHERE {where} "
        f"GROUP BY {group_sql} ORDER BY {order_sql} ASC"
    )
    return _finalize_rendered(
        plan,
        renderer,
        sql,
        consumed,
        result_schema=tuple(schema),
        grouping_keys=(dim,),
        comparison_labels=labels,
    )


def _render_comparison(plan: QueryPlan, consumed: set[str]) -> RenderedQuery | None:
    if plan.comparison == "period":
        if (
            len(plan.periods) != 2
            or plan.branch_comparison is not None
            or plan.rank_n is not None
            or plan.daily_average
        ):
            return None
        if plan.grouping in {"day", "month", "document_type"}:
            return None
        where = _where_checked(plan, consumed)
        if where is None:
            return None
        consumed.add("comparison:period")
        if plan.grouping is not None:
            return _render_grouped_comparison(plan, consumed, where, mode="period")
        left, right = plan.periods
        left_pred = f"Fecha >= '{left.start}' AND Fecha < '{left.end}'"
        right_pred = f"Fecha >= '{right.start}' AND Fecha < '{right.end}'"
        left_expr = _consume_comparison_side(plan, consumed, left_pred, else_zero=True)
        right_expr = _consume_comparison_side(
            plan, consumed, right_pred, else_zero=True
        )
        if left_expr is None or right_expr is None:
            return None
        sql = (
            f"SELECT {left_expr} AS valor_a, {right_expr} AS valor_b "
            f"FROM banco_datos WHERE {where}"
        )
        return _finalize_rendered(
            plan,
            "period_comparison",
            sql,
            consumed,
            result_schema=("valor_a", "valor_b"),
            comparison_labels=(left.label, right.label),
        )
    if plan.comparison == "branches":
        if (
            plan.branch_comparison is None
            or len(plan.branch_comparison) != 2
            or plan.branch_comparison[0] == plan.branch_comparison[1]
            or len(plan.periods) != 1
            or plan.rank_n is not None
            or plan.daily_average
        ):
            return None
        if plan.grouping in {"branch", "document_type"}:
            return None
        where = _where_checked(plan, consumed, branch_comparison=plan.branch_comparison)
        if where is None:
            return None
        consumed.add("comparison:branches")
        if plan.grouping is not None:
            return _render_grouped_comparison(plan, consumed, where, mode="branches")
        first, second = plan.branch_comparison
        left_cond = f"DocumentosCodigo = '{first}'"
        right_cond = f"DocumentosCodigo = '{second}'"
        left_expr = _consume_comparison_side(plan, consumed, left_cond, else_zero=False)
        right_expr = _consume_comparison_side(
            plan, consumed, right_cond, else_zero=False
        )
        if left_expr is None or right_expr is None:
            return None
        sql = (
            f"SELECT {left_expr} AS valor_a, {right_expr} AS valor_b "
            f"FROM banco_datos WHERE {where}"
        )
        return _finalize_rendered(
            plan,
            "branch_comparison",
            sql,
            consumed,
            result_schema=("valor_a", "valor_b"),
            comparison_labels=(first, second),
        )
    return None


def _dimension_sql(
    plan: QueryPlan, *, ranking: bool
) -> tuple[str, str, str | None] | None:
    dim = plan.grouping
    if dim == "branch":
        return (
            "DocumentosCodigo AS clave",
            "DocumentosCodigo",
            "DocumentosCodigo IS NOT NULL" if ranking else None,
        )
    if dim == "brand":
        return (
            "marca AS clave",
            "marca",
            "NULLIF(LTRIM(RTRIM(marca)), '') IS NOT NULL" if ranking else None,
        )
    if dim == "supplier":
        if ranking:
            return "proveedor AS clave", "proveedor", "proveedor IS NOT NULL"
        return (
            "UPPER(LTRIM(RTRIM(proveedor))) AS clave",
            "UPPER(LTRIM(RTRIM(proveedor)))",
            None,
        )
    if dim == "vendor":
        if ranking:
            return (
                "CONVERT(varchar(40), vendedor_codigo) AS clave",
                "CONVERT(varchar(40), vendedor_codigo)",
                "NULLIF(LTRIM(RTRIM(CONVERT(varchar(40), vendedor_codigo))), '') IS NOT NULL",
            )
        return (
            "COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR') AS clave",
            "COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')",
            None,
        )
    if dim == "product":
        return (
            "ArticulosCodigo AS clave",
            "ArticulosCodigo",
            "ArticulosCodigo IS NOT NULL" if ranking else None,
        )
    if dim == "category":
        if ranking:
            return (
                "UPPER(LTRIM(RTRIM(categoria))) AS clave",
                "UPPER(LTRIM(RTRIM(categoria)))",
                "NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL",
            )
        return "categoria AS clave", "categoria", None
    if dim == "customer":
        return (
            "TercerosID AS clave",
            "TercerosID",
            "TercerosID IS NOT NULL" if ranking else None,
        )
    if dim == "day":
        return (
            "CONVERT(varchar(10), Fecha, 120) AS clave",
            "CONVERT(varchar(10), Fecha, 120)",
            "Fecha IS NOT NULL" if ranking else None,
        )
    if dim == "month":
        return "CAST(MONTH(Fecha) AS varchar(2)) AS clave", "MONTH(Fecha)", None
    if dim == "weekday":
        return f"{_WEEKDAY_CASE} AS clave", _WEEKDAY_INDEX, None
    if dim == "credit_cash":
        expr = "CASE WHEN DiasCredito = 0 THEN 'Contado' ELSE 'Credito' END"
        return f"{expr} AS clave", expr, None
    return None


def _name_column(dim: str | None) -> str | None:
    if dim == "vendor":
        return "MAX(VendedorFactura) AS nombre"
    if dim == "product":
        return "MAX(ArticulosNombre) AS nombre"
    if dim == "customer":
        return "MAX(TercerosNombres) AS nombre"
    return None


def _render_daily_average(plan: QueryPlan, consumed: set[str]) -> RenderedQuery | None:
    if (
        not plan.daily_average
        or plan.comparison is not None
        or plan.rank_n is not None
        or plan.sql_override
        or plan.grouping != "month"
        or not plan.monthly
        or len(plan.periods) != 1
    ):
        return None
    column = _consume_metric_column(plan, consumed)
    if column is None:
        return None
    where = _where_checked(plan, consumed, columns_extra=["MONTH(Fecha) IS NOT NULL"])
    if where is None:
        return None
    consumed.update({"grouping:month", "monthly", "daily_average"})
    sql = (
        "SELECT CAST(dias.mes AS varchar(2)) AS clave, "
        "CAST(AVG(dias.total_dia) AS decimal(18, 2)) AS valor FROM ("
        "SELECT MONTH(Fecha) AS mes, Fecha AS dia, "
        f"SUM({column}) AS total_dia FROM banco_datos WHERE {where} "
        "GROUP BY MONTH(Fecha), Fecha) AS dias "
        "GROUP BY dias.mes ORDER BY dias.mes"
    )
    return _finalize_rendered(
        plan,
        "daily_average",
        sql,
        consumed,
        result_schema=("clave", "valor"),
        grouping_keys=("month",),
    )


def _render_override(plan: QueryPlan, consumed: set[str]) -> RenderedQuery | None:
    if (
        plan.sql_override is None
        or plan.metric != "j3"
        or plan.special != "j3_warehouse"
        or plan.tax_mode != "none"
        or plan.comparison is not None
        or plan.grouping is not None
        or plan.filters
        or plan.rank_n is not None
        or plan.daily_average
        or plan.monthly
        or plan.branch_comparison is not None
        or plan.minimum_documents is not None
        or not plan.periods
    ):
        return None
    consumed.update({"metric:j3", "special:j3_warehouse", "sql_override"})
    for index in range(len(plan.periods)):
        consumed.add(f"period:{index}")
    return _finalize_rendered(
        plan,
        "j3_override",
        plan.sql_override,
        consumed,
    )


def render_plan_detailed(plan: QueryPlan) -> RenderedQuery | None:
    consumed: set[str] = set()
    if plan.sql_override:
        return _render_override(plan, consumed)
    if plan.grouping == "document_type":
        return _render_document_type(plan, consumed)
    if plan.metric == "special":
        return _render_special(plan, consumed)
    if plan.comparison:
        return _render_comparison(plan, consumed)
    if plan.daily_average:
        return _render_daily_average(plan, consumed)
    value = _consume_metric_expression(plan, consumed)
    if value is None:
        return None
    if plan.grouping is None:
        where = _where_checked(plan, consumed)
        if where is None:
            return None
        sql = f"SELECT {value} AS valor FROM banco_datos WHERE {where}"
        return _finalize_rendered(
            plan,
            "scalar",
            sql,
            consumed,
            result_schema=("valor",),
        )
    if plan.grouping == "month" and plan.monthly and len(plan.periods) == 1:
        extra_filters: list[str] = []
        if plan.metric in {"ticket", "count_invoices", "count_sales"}:
            extra_filters.append("NumeroDocumento IS NOT NULL")
        where = _where_checked(
            plan,
            consumed,
            columns_extra=["MONTH(Fecha) IS NOT NULL"] + extra_filters,
        )
        if where is None:
            return None
        consumed.update({"grouping:month", "monthly"})
        sql = (
            "SELECT CAST(MONTH(Fecha) AS varchar(2)) AS clave, "
            f"{value} AS valor FROM banco_datos WHERE {where} "
            "GROUP BY MONTH(Fecha) ORDER BY MONTH(Fecha)"
        )
        return _finalize_rendered(
            plan,
            "monthly_trend",
            sql,
            consumed,
            result_schema=("clave", "valor"),
            grouping_keys=("month",),
        )
    ranking = plan.rank_n is not None
    if ranking:
        if (
            plan.rank_n is None
            or not 1 <= plan.rank_n <= 20
            or plan.grouping not in _RANK_DIMS
            or plan.rank_direction not in {"ASC", "DESC"}
        ):
            return None
    dimension = _dimension_sql(plan, ranking=ranking)
    if dimension is None or plan.grouping is None:
        return None
    consumed.add(f"grouping:{plan.grouping}")
    if ranking:
        consumed.add("rank:size")
        consumed.add("rank:direction")
    if plan.grouping == "month" and plan.monthly:
        consumed.add("monthly")
    key_sql, group_sql, not_null_filter = dimension
    name_sql = _name_column(plan.grouping)
    extra: list[str] = []
    if not_null_filter:
        extra.append(not_null_filter)
    where = _where_checked(plan, consumed, columns_extra=extra)
    if where is None:
        return None
    columns = [key_sql]
    schema = ["clave"]
    if name_sql:
        columns.append(name_sql)
        schema.append("nombre")
    columns.append(f"{value} AS valor")
    schema.append("valor")
    select_list = ", ".join(columns)
    if ranking:
        sql = (
            f"SELECT TOP {plan.rank_n} {select_list} FROM banco_datos "
            f"WHERE {where} GROUP BY {group_sql} "
            f"ORDER BY valor {plan.rank_direction}, clave ASC"
        )
        renderer = "ranking"
    else:
        order_sql = group_sql
        if plan.grouping == "month":
            order_sql = "MONTH(Fecha)"
        sql = (
            f"SELECT {select_list} FROM banco_datos WHERE {where} "
            f"GROUP BY {group_sql} ORDER BY {order_sql} ASC"
        )
        renderer = "grouped"
    return _finalize_rendered(
        plan,
        renderer,
        sql,
        consumed,
        result_schema=tuple(schema),
        grouping_keys=(plan.grouping,),
    )


def render_plan(plan: QueryPlan) -> str | None:
    rendered = render_plan_detailed(plan)
    return rendered.sql if rendered is not None else None


def deterministic_sql(question: str) -> str | None:
    result = _parse_question(question)
    if result.plan is None:
        return None
    return render_plan(result.plan)


def _classify_failure(question: str, result: ParseResult) -> tuple[str, str]:
    raw = _fold(question)
    if result.failure_kind == "ambiguous":
        return (
            "ambiguous",
            result.message
            or "La pregunta es ambigua. Indique el periodo, la sucursal o la métrica.",
        )
    if result.failure_kind == "unsupported":
        has_period = bool(
            re.search(
                rf"\b(?:{_MONTH_ALT}|hoy|ayer)\b|\b(?:19|20)\d{{2}}\b|"
                r"\b(?:este\s+mes|este\s+ano|mes\s+pasado|ultimos?\s+\d+\s+dias?)\b",
                raw,
            )
        )
        generic = (result.message or "").startswith("No se reconoció")
        if generic and not has_period:
            return (
                "ambiguous",
                "Indique un periodo cerrado (mes, año, rango, «este mes», "
                "«este año» o «últimos N días») para responder la consulta.",
            )
        return (
            "unsupported",
            result.message
            or "Esa pregunta no está soportada con los cálculos disponibles.",
        )
    if not raw:
        return ("ambiguous", "Escribe una pregunta de negocio.")
    if re.search(
        r"\b(?:promedio|media|minim[oa]s?|maxim[oa]s?|mediana|percentil\w*)\b", raw
    ):
        if not re.search(r"\b(?:este|esta|en|de|del|cada|ultimos?)\b", raw):
            pass
        return (
            "ambiguous",
            "Indique si el promedio o extremo es por día, por documento o por línea; "
            "indique también un periodo cerrado.",
        )
    if not re.search(
        rf"\b(?:{_MONTH_ALT}|hoy|ayer|semana|trimestre|ano|mes)\b|\b(?:19|20)\d{{2}}\b|"
        r"\b(?:este\s+mes|este\s+ano|mes\s+pasado|ultimos?\s+\d+\s+dias?)\b",
        raw,
    ):
        return (
            "ambiguous",
            "Indique un periodo cerrado (mes, año, rango, «este mes», "
            "«este año» o «últimos N días») para responder la consulta.",
        )
    return (
        "unsupported",
        "Esa pregunta no está soportada por los cálculos determinísticos "
        "disponibles. Reformule con una métrica y una agrupación soportadas.",
    )


_BUSINESS_HINT_RE = re.compile(
    r"\b(?:venta|ventas|vende|vendio|vendieron|vendimos|factur\w*|costo|costos|"
    r"margen|utilidad|ganancia|iva|ticket|valor|valores|cantidad|cantidades|"
    r"producto|productos|cliente|clientes|marca|marcas|vendedor|vendedores|"
    r"categoria|categorias|subcategoria|subcategorias|factura|facturas|"
    r"documento|documentos|proveedor|proveedores|sucursal|sucursales|sede|sedes|"
    r"bodega|bodegas|compra|compras|inventario|rotacion|cartera|desempeno|"
    r"transaccion|transacciones|devolucion|devoluciones|descuento|impuesto|"
    r"bruto|bruta|neto|neta|promedio|media|minimo|maximo|mediana)\b"
)


_UNRENDERABLE_MESSAGE = (
    "La combinación solicitada no está soportada por el generador "
    "determinístico. Reformule con una métrica, un periodo y una agrupación soportadas."
)


def _otif_fixed_report_result(raw: str) -> ParseResult | None:
    if not re.search(r"\botif\b", raw):
        return None
    return _fixed_report_refusal(raw, j3=bool(re.search(r"\bj3\s*system\b", raw)))


def deterministic_refusal(question: str) -> tuple[str, str] | None:
    result = _parse_question(question)
    if result.plan is not None:
        if render_plan(result.plan) is not None:
            return None
        return ("unsupported", _UNRENDERABLE_MESSAGE)
    raw = _fold(question)
    if not raw:
        return ("ambiguous", "Escribe una pregunta de negocio.")
    fixed = _otif_fixed_report_result(raw)
    if fixed is not None:
        return (
            "unsupported",
            fixed.message
            or "El informe fijo solicitado no está soportado por los cálculos revisados.",
        )
    # Manager-report and non-financial conversational questions are routed by
    # the application layer, not refused as a business query.
    if re.search(r"\b(?:informe|reporte|report)\b", raw):
        return None
    if not _BUSINESS_HINT_RE.search(raw):
        return None
    return _classify_failure(question, result)


def clarification(question: str) -> str | None:
    result = _parse_question(question)
    if result.plan is not None:
        if render_plan(result.plan) is not None:
            return None
        return _UNRENDERABLE_MESSAGE
    raw = _fold(question)
    fixed = _otif_fixed_report_result(raw) if raw else None
    if fixed is not None:
        return (
            fixed.message
            or "El informe fijo solicitado no está soportado por los cálculos revisados."
        )
    kind, message = _classify_failure(question, result)
    if kind == "ambiguous":
        return message
    if re.search(
        r"\b(?:venta|factur|margen|utilidad|ganancia|ticket|devoluc|compara|"
        r"marca|cliente|producto|sucursal|bodega|costo|iva|cantidad)\b",
        _fold(question),
    ):
        return message
    return None


def route_deterministic(question: str) -> DeterministicRoute:
    """Classify before cache lookup/model: sql, refusal, or unrecognized."""
    result = _parse_question(question)
    if result.plan is not None:
        rendered = render_plan_detailed(result.plan)
        if rendered is not None:
            return DeterministicRoute("sql", sql=rendered.sql)
        return DeterministicRoute(
            "refusal",
            failure_kind="unsupported",
            message=_UNRENDERABLE_MESSAGE,
        )
    refusal = deterministic_refusal(question)
    if refusal is None:
        return DeterministicRoute("unrecognized")
    kind, message = refusal
    return DeterministicRoute("refusal", failure_kind=kind, message=message)


def render_plan_for(question: str) -> QueryPlan | None:
    return build_query_plan(question)
