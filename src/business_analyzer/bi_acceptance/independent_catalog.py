"""Independent 300-question Spanish BI acceptance set.

The questions and reference SQL are authored from the metric definitions and
calendar windows, not by calling the production SQL generator. They use closed
2023/2024 periods to remain disjoint from the permanent 144-question catalog
while still exercising scalar, monthly, comparison, grouped, and ranking
shapes on every acceptance surface.
"""

from __future__ import annotations

from typing import Any

_SURFACES = ["engine", "vanna_http", "bff_http", "inbox_http"]
_EXCLUSIONS = "DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')"
_INVOICES = "DocumentosCodigo IN ('FED', 'FEF', 'FET')"

_MONTHS = (
    ("enero", 1),
    ("febrero", 2),
    ("marzo", 3),
    ("abril", 4),
    ("mayo", 5),
    ("junio", 6),
    ("julio", 7),
    ("agosto", 8),
    ("septiembre", 9),
    ("octubre", 10),
    ("noviembre", 11),
    ("diciembre", 12),
)
_BRANCHES = (
    ("", None),
    (" del Almacén Principal", "FED"),
    (" de Calle 5", "FET"),
    (" de Sika Center", "FEF"),
)


def _q(
    index: int,
    category: str,
    question: str,
    comparison: str,
    sql: str,
    metric_id: str,
) -> dict[str, Any]:
    return {
        "id": f"ind-{index:03d}",
        "category": category,
        "question": question,
        "surfaces": list(_SURFACES),
        "reference_sql": sql.strip(),
        "comparison": comparison,
        "metric_id": metric_id,
        "expect_failure": None,
        "expected_phrases": None,
        "notes": "Independent 300-question acceptance set; closed 2023/2024 periods.",
        "execute_reference": True,
    }


def _window(year: int, month: int) -> tuple[str, str]:
    start_month = f"{month:02d}"
    if month == 12:
        end = f"{year + 1:04d}-01-01"
    else:
        end = f"{year:04d}-{month + 1:02d}-01"
    return f"{year:04d}-{start_month}-01", end


def _range_predicate(year: int, month: int) -> str:
    start, end = _window(year, month)
    return f"Fecha >= '{start}' AND Fecha < '{end}'"


def _branch_sql(branch_code: str | None) -> str:
    return f" AND DocumentosCodigo = '{branch_code}'" if branch_code else ""


def _scalar_sql(metric: str, year: int, month: int, branch_code: str | None) -> str:
    period = _range_predicate(year, month)
    branch = _branch_sql(branch_code)
    base_where = f"{period}{branch} AND {_EXCLUSIONS}"
    if metric == "sales_sin":
        return (
            "SELECT CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {base_where}"
        )
    if metric == "sales_con":
        return (
            "SELECT CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {base_where}"
        )
    if metric == "cost":
        return (
            "SELECT CAST(SUM(ValorCosto) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {base_where}"
        )
    if metric == "profit":
        return (
            "SELECT CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {base_where}"
        )
    if metric == "tax":
        return (
            "SELECT CAST(SUM(TotalMasIva - TotalSinIva) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {base_where}"
        )
    if metric == "quantity":
        return (
            "SELECT CAST(SUM(Cantidad) AS decimal(18, 2)) AS valor "
            f"FROM banco_datos WHERE {base_where}"
        )
    if metric == "margin":
        return (
            "SELECT CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2)) AS numerador, "
            "CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS denominador "
            f"FROM banco_datos WHERE {base_where}"
        )
    if metric == "ticket_sin":
        return (
            "SELECT CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS numerador, "
            "COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS denominador "
            f"FROM banco_datos WHERE {base_where} AND {_INVOICES} "
            "AND NumeroDocumento IS NOT NULL"
        )
    if metric == "ticket_con":
        return (
            "SELECT CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS numerador, "
            "COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS denominador "
            f"FROM banco_datos WHERE {base_where} AND {_INVOICES} "
            "AND NumeroDocumento IS NOT NULL"
        )
    if metric in {"documents", "invoices", "sales_count"}:
        invoice_filter = (
            f" AND {_INVOICES}" if metric in {"invoices", "sales_count"} else ""
        )
        return (
            "SELECT COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS valor "
            f"FROM banco_datos WHERE {base_where}{invoice_filter} "
            "AND NumeroDocumento IS NOT NULL"
        )
    raise ValueError(metric)


_SCALAR_METRICS = (
    (
        "sales_sin",
        "¿Cuál fue el total de ventas sin IVA{branch} en {month} de {year}?",
        "decimal_sum",
        "ventas_sin_iva",
    ),
    (
        "sales_con",
        "¿Cuál fue el total de ventas con IVA{branch} en {month} de {year}?",
        "decimal_sum",
        "ventas_con_iva",
    ),
    (
        "cost",
        "¿Cuál fue el costo de ventas{branch} en {month} de {year}?",
        "decimal_sum",
        "costo",
    ),
    (
        "profit",
        "¿Cuál fue la utilidad bruta{branch} en {month} de {year}?",
        "decimal_sum",
        "utilidad_bruta",
    ),
    (
        "tax",
        "¿Cuánto IVA hubo en las ventas{branch} en {month} de {year}?",
        "decimal_sum",
        "iva",
    ),
    (
        "quantity",
        "¿Cuál fue la cantidad neta vendida{branch} en {month} de {year}?",
        "decimal_sum",
        "cantidad_neta",
    ),
    (
        "ticket_sin",
        "¿Cuál fue el ticket promedio sin IVA{branch} en {month} de {year}?",
        "ratio",
        "ticket_sin_iva",
    ),
    (
        "ticket_con",
        "¿Cuál fue el ticket promedio con IVA{branch} en {month} de {year}?",
        "ratio",
        "ticket_con_iva",
    ),
    (
        "margin",
        "¿Cuál fue el margen bruto{branch} en {month} de {year}?",
        "percentage",
        "margen_bruto",
    ),
    (
        "documents",
        "¿Cuántos documentos hubo{branch} en {month} de {year}?",
        "integer",
        "documentos",
    ),
    (
        "invoices",
        "¿Cuántas facturas hubo{branch} en {month} de {year}?",
        "integer",
        "facturas",
    ),
    (
        "sales_count",
        "¿Cuántas ventas hubo{branch} en {month} de {year}?",
        "integer",
        "ventas",
    ),
)


def _monthly_bounds(year: int, end_month: int | None) -> tuple[str, str]:
    start = f"{year:04d}-01-01"
    if end_month is None:
        end = f"{year + 1:04d}-01-01"
    elif end_month == 12:
        end = f"{year + 1:04d}-01-01"
    else:
        end = f"{year:04d}-{end_month + 1:02d}-01"
    return start, end


def _monthly_value_sql(metric: str) -> str:
    if metric == "sales_sin":
        return "CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor"
    if metric == "sales_con":
        return "CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS valor"
    if metric == "cost":
        return "CAST(SUM(ValorCosto) AS decimal(18, 2)) AS valor"
    if metric == "profit":
        return "CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2)) AS valor"
    if metric == "tax":
        return "CAST(SUM(TotalMasIva - TotalSinIva) AS decimal(18, 2)) AS valor"
    if metric == "quantity":
        return "CAST(SUM(Cantidad) AS decimal(18, 2)) AS valor"
    if metric == "margin":
        return (
            "CAST(SUM(TotalSinIva - ValorCosto) / NULLIF(SUM(TotalSinIva), 0) "
            "AS decimal(18, 6)) AS valor"
        )
    if metric == "ticket_sin":
        return (
            "CAST(SUM(TotalSinIva) / NULLIF(COUNT(DISTINCT "
            "CONCAT(DocumentosCodigo, ':', NumeroDocumento)), 0) "
            "AS decimal(18, 2)) AS valor"
        )
    if metric == "ticket_con":
        return (
            "CAST(SUM(TotalMasIva) / NULLIF(COUNT(DISTINCT "
            "CONCAT(DocumentosCodigo, ':', NumeroDocumento)), 0) "
            "AS decimal(18, 2)) AS valor"
        )
    if metric == "documents":
        return "COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS valor"
    raise ValueError(metric)


def _monthly_sql(metric: str, year: int, end_month: int | None) -> str:
    start, end = _monthly_bounds(year, end_month)
    value = _monthly_value_sql(metric)
    extra = (
        " AND NumeroDocumento IS NOT NULL"
        if metric in {"documents", "ticket_sin", "ticket_con"}
        else ""
    )
    invoice = f" AND {_INVOICES}" if metric in {"ticket_sin", "ticket_con"} else ""
    return (
        "SELECT CAST(MONTH(Fecha) AS varchar(2)) AS clave, "
        f"{value} FROM banco_datos WHERE Fecha >= '{start}' AND Fecha < '{end}'"
        f"{extra}{invoice} AND {_EXCLUSIONS} "
        "GROUP BY MONTH(Fecha) ORDER BY MONTH(Fecha)"
    )


_MONTHLY_METRICS = (
    ("sales_sin", "¿Cuál fue el total de ventas sin IVA {period}?", "ventas_sin_iva"),
    ("sales_con", "¿Cuál fue el total de ventas con IVA {period}?", "ventas_con_iva"),
    ("cost", "¿Cuál fue el costo de ventas {period}?", "costo"),
    ("profit", "¿Cuál fue la utilidad bruta {period}?", "utilidad_bruta"),
    ("tax", "¿Cuánto IVA hubo en las ventas {period}?", "iva"),
    ("quantity", "¿Cuál fue la cantidad neta vendida {period}?", "cantidad_neta"),
    ("ticket_sin", "¿Cuál fue el ticket promedio sin IVA {period}?", "ticket_sin_iva"),
    ("ticket_con", "¿Cuál fue el ticket promedio con IVA {period}?", "ticket_con_iva"),
    ("margin", "¿Cuál fue el margen bruto {period}?", "margen_bruto"),
    ("documents", "¿Cuántos documentos hubo {period}?", "documentos"),
)
_MONTHLY_PERIODS = (
    (2024, None),
    (2023, None),
    (2024, 3),
    (2024, 6),
    (2024, 9),
    (2023, 3),
    (2023, 6),
    (2023, 9),
)


def _period_comparison_sql(metric: str, year_a: int, month: int, year_b: int) -> str:
    pred_a = _range_predicate(year_a, month)
    pred_b = _range_predicate(year_b, month)
    if metric == "sales_sin":
        left, right = "TotalSinIva", "TotalSinIva"
    elif metric == "sales_con":
        left, right = "TotalMasIva", "TotalMasIva"
    elif metric == "profit":
        left = right = "TotalSinIva - ValorCosto"
    elif metric == "tax":
        left = right = "TotalMasIva - TotalSinIva"
    else:
        left = right = ""
    if metric == "documents":
        return (
            "SELECT COUNT(DISTINCT CASE WHEN "
            f"{pred_a} THEN CONCAT(DocumentosCodigo, ':', NumeroDocumento) END) AS valor_a, "
            "COUNT(DISTINCT CASE WHEN "
            f"{pred_b} THEN CONCAT(DocumentosCodigo, ':', NumeroDocumento) END) AS valor_b "
            "FROM banco_datos WHERE ("
            f"({pred_a}) OR ({pred_b})) AND NumeroDocumento IS NOT NULL AND {_EXCLUSIONS}"
        )
    return (
        "SELECT CAST(SUM(CASE WHEN "
        f"{pred_a} THEN {left} ELSE 0 END) AS decimal(18, 2)) AS valor_a, "
        "CAST(SUM(CASE WHEN "
        f"{pred_b} THEN {right} ELSE 0 END) AS decimal(18, 2)) AS valor_b "
        f"FROM banco_datos WHERE (({pred_a}) OR ({pred_b})) AND {_EXCLUSIONS}"
    )


def _branch_comparison_sql(metric: str, year: int, month: int) -> str:
    pred = _range_predicate(year, month)
    if metric == "sales_sin":
        expr = "TotalSinIva"
    elif metric == "profit":
        expr = "TotalSinIva - ValorCosto"
    else:
        expr = "TotalMasIva - TotalSinIva"
    return (
        "SELECT CAST(SUM(CASE WHEN DocumentosCodigo = 'FED' THEN "
        f"{expr} END) AS decimal(18, 2)) AS valor_a, "
        "CAST(SUM(CASE WHEN DocumentosCodigo = 'FET' THEN "
        f"{expr} END) AS decimal(18, 2)) AS valor_b "
        "FROM banco_datos WHERE "
        f"{pred} AND DocumentosCodigo IN ('FED', 'FET') AND {_EXCLUSIONS}"
    )


def _grouped_sql(kind: str, year: int, month: int) -> str:
    pred = _range_predicate(year, month)
    if kind == "branch_profit":
        return (
            "SELECT DocumentosCodigo AS clave, "
            "CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2)) AS valor "
            "FROM banco_datos WHERE "
            f"{pred} AND DocumentosCodigo IS NOT NULL AND {_EXCLUSIONS} "
            "GROUP BY DocumentosCodigo"
        )
    return (
        "SELECT categoria AS clave, "
        "CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor "
        "FROM banco_datos WHERE "
        f"{pred} AND categoria IS NOT NULL AND {_EXCLUSIONS} GROUP BY categoria"
    )


def _ranking_sql(kind: str, year: int, month: int) -> str:
    pred = _range_predicate(year, month)
    if kind == "category_sales":
        return (
            "SELECT TOP 3 UPPER(LTRIM(RTRIM(categoria))) AS clave, "
            "CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor "
            "FROM banco_datos WHERE "
            f"{pred} AND NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL AND {_EXCLUSIONS} "
            "GROUP BY UPPER(LTRIM(RTRIM(categoria))) ORDER BY valor DESC, clave ASC"
        )
    if kind == "product_profit":
        return (
            "SELECT TOP 5 ArticulosCodigo AS clave, "
            "CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2)) AS valor "
            "FROM banco_datos WHERE "
            f"{pred} AND ArticulosCodigo IS NOT NULL AND {_EXCLUSIONS} "
            "GROUP BY ArticulosCodigo ORDER BY valor DESC, clave ASC"
        )
    return (
        "SELECT TOP 5 proveedor AS clave, "
        "CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor "
        "FROM banco_datos WHERE "
        f"{pred} AND proveedor IS NOT NULL AND {_EXCLUSIONS} "
        "GROUP BY proveedor ORDER BY valor ASC, clave ASC"
    )


def independent_questions() -> list[dict[str, Any]]:
    """Return exactly 300 independent reviewed acceptance questions."""
    items: list[dict[str, Any]] = []
    index = 0

    # 120 scalar period totals, rotating branches and months across 2024.
    # Sika Center has no 2024 rows; use only the branches represented in 2024.
    branches_2024 = _BRANCHES[:3]
    for metric_index, (metric, template, comparison, metric_id) in enumerate(
        _SCALAR_METRICS
    ):
        for month_index in range(10):
            month_name, month_number = _MONTHS[month_index]
            branch_phrase, branch_code = branches_2024[
                (metric_index + month_index) % len(branches_2024)
            ]
            index += 1
            question = template.format(
                branch=branch_phrase, month=month_name, year=2024
            )
            if branch_code:
                category = "branch_sales"
            elif metric in {"invoices", "sales_count"}:
                category = "invoices"
            elif metric in {"profit", "margin", "ticket_sin", "ticket_con"}:
                category = "profitability"
            else:
                category = "sales_history"
            items.append(
                _q(
                    index,
                    category,
                    question,
                    comparison,
                    _scalar_sql(metric, 2024, month_number, branch_code),
                    metric_id,
                )
            )

    # 80 monthly trend questions: 10 metrics x 8 closed periods.
    for metric, template, metric_id in _MONTHLY_METRICS:
        for year, end_month in _MONTHLY_PERIODS:
            period_text = (
                f"cada mes de {year} hasta {_MONTHS[end_month - 1][0]}"
                if end_month
                else f"cada mes de {year}"
            )
            index += 1
            question = template.format(period=period_text)
            category = (
                "invoices"
                if metric in {"ticket_sin", "ticket_con"}
                else "profitability"
                if metric in {"profit", "margin"}
                else "sales_history"
            )
            items.append(
                _q(
                    index,
                    category,
                    question,
                    "grouped",
                    _monthly_sql(metric, year, end_month),
                    metric_id,
                )
            )

    # 50 period comparisons, 2024 vs 2023 across ten months.
    comparison_metrics = (
        ("sales_sin", "la venta sin IVA", "sales_history"),
        ("sales_con", "la venta con IVA", "sales_history"),
        ("profit", "la utilidad bruta", "profitability"),
        ("tax", "el IVA", "sales_history"),
        ("documents", "el número de documentos", "invoices"),
    )
    for metric, label, category in comparison_metrics:
        # 2023 coverage starts on 10 January; compare February-November instead.
        for month_index in range(1, 11):
            month_name, month_number = _MONTHS[month_index]
            index += 1
            question = (
                f"Compara {label} de {month_name} de 2024 contra "
                f"{month_name} de 2023."
            )
            items.append(
                _q(
                    index,
                    category,
                    question,
                    "pair",
                    _period_comparison_sql(metric, 2024, month_number, 2023),
                    metric,
                )
            )

    # 15 branch comparisons.
    branch_comparison_metrics = (
        ("sales_sin", "la venta sin IVA", "branch_sales", "ventas_sin_iva"),
        ("profit", "la utilidad bruta", "branch_sales", "utilidad_bruta"),
        ("tax", "el IVA", "branch_sales", "iva"),
    )
    for metric, label, category, metric_id in branch_comparison_metrics:
        for month_index in range(5):
            month_name, month_number = _MONTHS[month_index]
            index += 1
            question = (
                f"Compara {label} de {month_name} de 2024 entre "
                "Almacén Principal y Calle 5."
            )
            items.append(
                _q(
                    index,
                    category,
                    question,
                    "pair",
                    _branch_comparison_sql(metric, 2024, month_number),
                    metric_id,
                )
            )

    # 20 grouped calculations (branch profit and category sales).
    for month_index in range(10):
        month_name, month_number = _MONTHS[month_index]
        index += 1
        items.append(
            _q(
                index,
                "branch_sales",
                f"¿Cuál fue la utilidad bruta de cada sucursal en {month_name} de 2024?",
                "grouped",
                _grouped_sql("branch_profit", 2024, month_number),
                "utilidad_bruta",
            )
        )
        index += 1
        items.append(
            _q(
                index,
                "product_category",
                f"¿Cuál fue la venta sin IVA de cada categoría en {month_name} de 2024?",
                "grouped",
                _grouped_sql("category_sales", 2024, month_number),
                "ventas_sin_iva",
            )
        )

    # 15 rankings (category, product, supplier) across five months.
    for month_index in range(5):
        month_name, month_number = _MONTHS[month_index]
        index += 1
        items.append(
            _q(
                index,
                "product_category",
                f"¿Cuáles son las tres categorías con mayor venta sin IVA en {month_name} de 2024?",
                "ranking",
                _ranking_sql("category_sales", 2024, month_number),
                "ventas_sin_iva",
            )
        )
        index += 1
        items.append(
            _q(
                index,
                "product_category",
                f"¿Cuáles son los cinco productos con mayor utilidad bruta en {month_name} de 2024?",
                "ranking",
                _ranking_sql("product_profit", 2024, month_number),
                "utilidad_bruta",
            )
        )
        index += 1
        items.append(
            _q(
                index,
                "supplier_brand",
                f"¿Cuáles son los cinco proveedores con menor venta sin IVA en {month_name} de 2024?",
                "ranking",
                _ranking_sql("supplier_sales", 2024, month_number),
                "ventas_sin_iva",
            )
        )

    assert len(items) == 300
    return items
