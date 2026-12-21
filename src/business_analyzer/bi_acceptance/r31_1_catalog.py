"""R31.1 independent acceptance set: grouped comparisons and near-misses.

Reference SQL is authored from the business definitions, not by calling the
production SQL writer. Supported references run on SQL Server through the
ordinary acceptance runner; refusals carry no SQL.
"""

from __future__ import annotations

from typing import Any

_SURFACES = ["engine", "vanna_http", "bff_http", "inbox_http"]
_EXCLUSIONS = "DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')"
_INVOICES = "DocumentosCodigo IN ('FED', 'FEF', 'FET')"

_METRIC_QUESTION = {
    "sales_sin": "las ventas sin IVA",
    "sales_con": "las ventas con IVA",
    "profit": "la utilidad bruta",
    "tax": "el IVA",
    "quantity": "la cantidad neta vendida",
    "documents": "el número de documentos",
    "invoices": "el número de facturas",
    "sales_count": "el número de ventas",
    "customers": "los clientes distintos",
}

_METRIC_ID = {
    "sales_sin": "ventas_sin_iva",
    "sales_con": "ventas_con_iva",
    "cost": "costo",
    "profit": "utilidad_bruta",
    "tax": "iva",
    "quantity": "cantidad_neta",
    "documents": "conteo_documentos",
    "invoices": "conteo_facturas",
    "sales_count": "conteo_ventas",
    "customers": "clientes_distintos",
}

_DIM_QUESTION = {
    "brand": "marca",
    "vendor": "vendedor",
    "category": "categoría",
    "customer": "cliente",
    "product": "producto",
    "supplier": "proveedor",
    "branch": "sucursal",
    "day": "día",
}

_DIM_SQL = {
    "brand": "marca",
    "vendor": "COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')",
    "category": "categoria",
    "customer": "TercerosID",
    "product": "ArticulosCodigo",
    "supplier": "UPPER(LTRIM(RTRIM(proveedor)))",
    "branch": "DocumentosCodigo",
    "day": "CONVERT(varchar(10), Fecha, 120)",
}


def _q(
    index: int,
    category: str,
    question: str,
    comparison: str,
    *,
    sql: str | None = None,
    metric_id: str | None = None,
    expect_failure: str | None = None,
    notes: str = "",
) -> dict[str, Any]:
    return {
        "id": f"r311-{index:03d}",
        "category": category,
        "question": question,
        "surfaces": list(_SURFACES),
        "reference_sql": sql.strip() if isinstance(sql, str) else None,
        "comparison": comparison,
        "metric_id": metric_id,
        "expect_failure": expect_failure,
        "expected_phrases": None,
        "notes": notes or "R31.1 independent acceptance set.",
        "execute_reference": comparison
        in {
            "grouped_pair",
            "grouped",
            "truncated_grouped_pair",
            "decimal_sum",
            "integer",
            "member_set",
        }
        and isinstance(sql, str),
    }


def _pred(year: int, month: int) -> str:
    start = f"{year:04d}-{month:02d}-01"
    if month == 12:
        end = f"{year + 1:04d}-01-01"
    else:
        end = f"{year:04d}-{month + 1:02d}-01"
    return f"(Fecha >= '{start}' AND Fecha < '{end}')"


def _metric_where(metric: str) -> list[str]:
    if metric == "documents":
        return ["NumeroDocumento IS NOT NULL"]
    if metric in {"invoices", "sales_count"}:
        return [_INVOICES, "NumeroDocumento IS NOT NULL"]
    if metric == "customers":
        return ["TercerosID IS NOT NULL"]
    return []


def _case_value(metric: str, condition: str) -> str:
    if metric == "sales_sin":
        return (
            f"CAST(SUM(CASE WHEN {condition} THEN TotalSinIva ELSE 0 END) "
            "AS decimal(18, 2))"
        )
    if metric == "sales_con":
        return (
            f"CAST(SUM(CASE WHEN {condition} THEN TotalMasIva ELSE 0 END) "
            "AS decimal(18, 2))"
        )
    if metric == "profit":
        return (
            f"CAST(SUM(CASE WHEN {condition} THEN TotalSinIva - ValorCosto "
            "ELSE 0 END) AS decimal(18, 2))"
        )
    if metric == "tax":
        return (
            f"CAST(SUM(CASE WHEN {condition} THEN TotalMasIva - TotalSinIva "
            "ELSE 0 END) AS decimal(18, 2))"
        )
    if metric == "quantity":
        return (
            f"CAST(SUM(CASE WHEN {condition} THEN Cantidad ELSE 0 END) "
            "AS decimal(18, 2))"
        )
    if metric in {"documents", "invoices", "sales_count"}:
        return (
            f"COUNT(DISTINCT CASE WHEN ({condition}) AND "
            "NumeroDocumento IS NOT NULL THEN "
            "CONCAT(DocumentosCodigo, ':', NumeroDocumento) END)"
        )
    if metric == "customers":
        return f"COUNT(DISTINCT CASE WHEN {condition} THEN TercerosID END)"
    raise ValueError(metric)


def _filters_sql(
    *,
    brand: str | None = None,
    category: str | None = None,
    quantity_ge: bool = False,
    quantity_gt: bool = False,
) -> list[str]:
    parts: list[str] = []
    if brand:
        parts.append(f"UPPER(LTRIM(RTRIM(marca))) = '{brand}'")
    if category:
        parts.append(f"UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) = '{category}'")
    if quantity_ge:
        parts.append("Cantidad >= 0")
    if quantity_gt:
        parts.append("Cantidad > 0")
    return parts


def _period_grouped_sql(
    metric: str,
    dim: str,
    *,
    year_a: int = 2024,
    year_b: int = 2023,
    month: int = 11,
    filters: list[str] | None = None,
) -> str:
    key = _DIM_SQL[dim]
    pred_a = _pred(year_a, month)
    pred_b = _pred(year_b, month)
    where = [f"(({pred_a}) OR ({pred_b}))"]
    where.extend(_metric_where(metric))
    where.extend(filters or [])
    where.append(_EXCLUSIONS)
    return (
        f"SELECT {key} AS clave, "
        f"{_case_value(metric, pred_a)} AS valor_a, "
        f"{_case_value(metric, pred_b)} AS valor_b "
        f"FROM banco_datos WHERE {' AND '.join(where)} "
        f"GROUP BY {key} ORDER BY {key} ASC"
    )


def _branch_grouped_sql(
    metric: str,
    dim: str,
    *,
    branches: tuple[str, str] = ("FED", "FET"),
    year: int = 2024,
    month: int = 11,
    filters: list[str] | None = None,
) -> str:
    key = _DIM_SQL[dim]
    pred = _pred(year, month)
    where = [
        pred,
        f"DocumentosCodigo IN ('{branches[0]}', '{branches[1]}')",
    ]
    where.extend(_metric_where(metric))
    where.extend(filters or [])
    where.append(_EXCLUSIONS)
    left = _case_value(metric, f"DocumentosCodigo = '{branches[0]}'")
    right = _case_value(metric, f"DocumentosCodigo = '{branches[1]}'")
    return (
        f"SELECT {key} AS clave, {left} AS valor_a, {right} AS valor_b "
        f"FROM banco_datos WHERE {' AND '.join(where)} "
        f"GROUP BY {key} ORDER BY {key} ASC"
    )


def _daily_average_sql(
    metric: str,
    year: int,
    *,
    branch: str | None = None,
) -> str:
    if metric == "sales_sin":
        column = "TotalSinIva"
    elif metric == "sales_con":
        column = "TotalMasIva"
    elif metric == "cost":
        column = "ValorCosto"
    elif metric == "profit":
        column = "TotalSinIva - ValorCosto"
    elif metric == "quantity":
        column = "Cantidad"
    else:
        raise ValueError(metric)
    start = f"{year:04d}-01-01"
    end = f"{year + 1:04d}-01-01"
    where = [
        f"(Fecha >= '{start}' AND Fecha < '{end}')",
        "MONTH(Fecha) IS NOT NULL",
    ]
    if branch:
        where.append(f"DocumentosCodigo = '{branch}'")
    where.append(_EXCLUSIONS)
    return (
        "SELECT CAST(mes AS varchar(2)) AS clave, "
        "CAST(AVG(total_dia) AS decimal(18, 2)) AS valor FROM ("
        "SELECT MONTH(Fecha) AS mes, Fecha AS dia, "
        f"SUM({column}) AS total_dia FROM banco_datos "
        f"WHERE {' AND '.join(where)} "
        "GROUP BY MONTH(Fecha), Fecha) AS dias "
        "GROUP BY mes ORDER BY mes"
    )


def r31_1_questions() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    index = 0

    def add(**kwargs: Any) -> None:
        nonlocal index
        index += 1
        items.append(_q(index, **kwargs))

    # 28 grouped period comparisons: 7 dimensions x 4 metrics.
    period_dims = (
        "brand",
        "vendor",
        "category",
        "customer",
        "product",
        "supplier",
        "branch",
    )
    period_metrics = ("sales_sin", "sales_con", "profit", "documents")
    for dim in period_dims:
        for metric in period_metrics:
            question = (
                f"Compara {_METRIC_QUESTION[metric]} por "
                f"{_DIM_QUESTION[dim]} de noviembre de 2024 contra "
                "noviembre de 2023."
            )
            category = (
                "invoices"
                if metric == "documents"
                else "profitability"
                if metric == "profit"
                else "sales_history"
            )
            # Unrestricted customer groupings exceed the staging and production
            # row caps; assert explicit truncation and a valid ordered prefix.
            comparison = (
                "truncated_grouped_pair" if dim == "customer" else "grouped_pair"
            )
            add(
                category=category,
                question=question,
                comparison=comparison,
                sql=_period_grouped_sql(metric, dim),
                metric_id=_METRIC_ID[metric],
            )

    # 28 grouped branch comparisons: 7 dimensions (including day) x 4 metrics.
    branch_dims = (
        "brand",
        "vendor",
        "category",
        "customer",
        "product",
        "supplier",
        "day",
    )
    branch_metrics = ("sales_sin", "sales_con", "profit", "documents")
    for dim in branch_dims:
        for metric in branch_metrics:
            question = (
                f"Compara {_METRIC_QUESTION[metric]} por "
                f"{_DIM_QUESTION[dim]} entre FED y FET en noviembre de 2024."
            )
            category = (
                "invoices"
                if metric == "documents"
                else "profitability"
                if metric == "profit"
                else "branch_sales"
            )
            add(
                category=category,
                question=question,
                comparison="grouped_pair",
                sql=_branch_grouped_sql(metric, dim),
                metric_id=_METRIC_ID[metric],
            )

    # 24 filtered comparisons: 12 period + 12 branch comparisons with a brand filter.
    for dim in ("vendor", "category", "customer", "product", "supplier", "branch"):
        for metric in ("sales_sin", "profit"):
            question = (
                f"Compara {_METRIC_QUESTION[metric]} por "
                f"{_DIM_QUESTION[dim]} de la marca SIKA de noviembre de 2024 "
                "contra noviembre de 2023."
            )
            add(
                category="supplier_brand",
                question=question,
                comparison="grouped_pair",
                sql=_period_grouped_sql(
                    metric,
                    dim,
                    filters=_filters_sql(brand="SIKA"),
                ),
                metric_id=_METRIC_ID[metric],
            )
    for dim in ("brand", "vendor", "category", "customer", "product", "supplier"):
        for metric in ("sales_sin", "profit"):
            question = (
                f"Compara {_METRIC_QUESTION[metric]} por "
                f"{_DIM_QUESTION[dim]} de la marca SIKA entre FED y FET "
                "en noviembre de 2024."
            )
            add(
                category="supplier_brand",
                question=question,
                comparison="grouped_pair",
                sql=_branch_grouped_sql(
                    metric,
                    dim,
                    filters=_filters_sql(brand="SIKA"),
                ),
                metric_id=_METRIC_ID[metric],
            )

    # 16 count/denominator combinations.
    for dim in ("brand", "vendor", "category", "product"):
        for metric in ("documents", "invoices"):
            question = (
                f"Compara {_METRIC_QUESTION[metric]} por "
                f"{_DIM_QUESTION[dim]} de octubre de 2024 contra "
                "octubre de 2023."
            )
            add(
                category="invoices",
                question=question,
                comparison="grouped_pair",
                sql=_period_grouped_sql(metric, dim, month=10),
                metric_id=_METRIC_ID[metric],
            )
    for dim in ("brand", "vendor", "category", "customer"):
        for metric in ("customers", "sales_count"):
            question = (
                f"Compara {_METRIC_QUESTION[metric]} por "
                f"{_DIM_QUESTION[dim]} entre FED y FET en noviembre de 2024."
            )
            add(
                category="branch_sales" if metric == "sales_count" else "customer",
                question=question,
                comparison="grouped_pair",
                sql=_branch_grouped_sql(metric, dim),
                metric_id=_METRIC_ID[metric],
            )

    # 16 unsupported grouping/combination questions.
    unsupported_grouping = (
        (
            "Compara las ventas por día de noviembre de 2024 contra noviembre de 2023.",
            "ambiguous",
        ),
        (
            "Compara las ventas por mes de noviembre de 2024 contra noviembre de 2023.",
            "ambiguous",
        ),
        (
            "Compara las ventas por bodega de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Compara las ventas por semana de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Compara las ventas por subcategoría de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Compara las ventas por marca y vendedor de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Compara las ventas por sucursal entre FED y FET en noviembre de 2024.",
            "unsupported",
        ),
        (
            "Top 5 marcas por ventas de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Promedio diario de ventas por marca de 2024.",
            "ambiguous",
        ),
        (
            "Compara las ventas por tipo de documento de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Compara las ventas por porcentaje de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Compara las ventas por empleado de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Compara las ventas por marca de noviembre de 2024 contra 2023.",
            "ambiguous",
        ),
        (
            "Compara las ventas por municipio de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Compara las ventas por marca con descuento de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Compara las ventas por marca excepto FEF de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
    )
    for question, failure in unsupported_grouping:
        add(
            category="refusal",
            question=question,
            comparison=failure,
            expect_failure=failure,
        )

    # 12 daily average / monthly interactions: 6 supported + 6 refusals.
    daily_supported = (
        (
            "Promedio diario de ventas sin IVA de cada mes de 2024",
            "sales_sin",
            2024,
            None,
            "sales_history",
        ),
        (
            "Promedio diario de ventas con IVA de cada mes de 2023",
            "sales_con",
            2023,
            None,
            "sales_history",
        ),
        (
            "Promedio diario de costo de ventas de cada mes de 2024",
            "cost",
            2024,
            None,
            "profitability",
        ),
        (
            "Promedio diario de la utilidad bruta de cada mes de 2024",
            "profit",
            2024,
            None,
            "profitability",
        ),
        (
            "Promedio diario de la cantidad neta vendida de cada mes de 2024",
            "quantity",
            2024,
            None,
            "sales_history",
        ),
        (
            "Promedio diario de ventas sin IVA de la sucursal FEF de cada mes de 2024",
            "sales_sin",
            2024,
            "FEF",
            "branch_sales",
        ),
    )
    for question, metric, year, branch, category in daily_supported:
        add(
            category=category,
            question=question,
            comparison="grouped",
            sql=_daily_average_sql(metric, year, branch=branch),
            metric_id=_METRIC_ID[metric],
        )
    monthly_refusals = (
        (
            "Ventas por mes de 2024 por marca",
            "unsupported",
        ),
        (
            "Ventas sin IVA de cada mes en noviembre de 2024",
            "ambiguous",
        ),
        (
            "Ventas sin IVA por mes de noviembre de 2024",
            "ambiguous",
        ),
        (
            "Promedio diario de ventas sin IVA por marca de 2024",
            "ambiguous",
        ),
        (
            "Promedio diario de ticket por mes de 2024",
            "unsupported",
        ),
        (
            "Ventas sin IVA de este mes con el mes pasado",
            "unsupported",
        ),
    )
    for question, failure in monthly_refusals:
        add(
            category="refusal",
            question=question,
            comparison=failure,
            expect_failure=failure,
        )

    # 12 ranking/comparison ambiguity refusals.
    ranking_refusals = (
        (
            "Top 10 marcas comparando ventas de 2024 contra 2023.",
            "unsupported",
        ),
        (
            "Top 10 marcas por crecimiento de ventas en noviembre de 2024.",
            "unsupported",
        ),
        (
            "Top 5 productos por margen y ventas en noviembre de 2024.",
            "unsupported",
        ),
        (
            "Compara ventas y utilidad por marca de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Top 5 marcas por porcentaje de crecimiento en noviembre de 2024.",
            "unsupported",
        ),
        (
            "Ranking de marcas por variación de ventas en noviembre de 2024.",
            "unsupported",
        ),
        (
            "Top 10 clientes por número de facturas y monto en noviembre de 2024.",
            "unsupported",
        ),
        (
            "Compara las ventas por marca y por vendedor de noviembre de 2024 contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Top 5 marcas por mayor crecimiento en noviembre de 2024.",
            "unsupported",
        ),
        (
            "Compara el promedio de ventas por marca de noviembre de 2024 contra noviembre de 2023.",
            "ambiguous",
        ),
        (
            "Top 10 marcas contra noviembre de 2023.",
            "unsupported",
        ),
        (
            "Compara las ventas por marca de noviembre de 2024 vs 2023.",
            "ambiguous",
        ),
    )
    for question, failure in ranking_refusals:
        add(
            category="refusal",
            question=question,
            comparison=failure,
            expect_failure=failure,
        )

    # 8 special report renderer combinations: 4 supported + 4 refusals.
    add(
        category="product_category",
        question=(
            "¿Cuántos productos tuvieron utilidad bruta negativa en la marca SIKA "
            "en noviembre de 2024?"
        ),
        comparison="integer",
        sql=(
            "SELECT COUNT(*) AS valor FROM (SELECT ArticulosCodigo "
            "FROM banco_datos WHERE (Fecha >= '2024-11-01' AND Fecha < '2024-12-01') "
            "AND UPPER(LTRIM(RTRIM(marca))) = 'SIKA' "
            f"AND {_EXCLUSIONS} GROUP BY ArticulosCodigo "
            "HAVING SUM(TotalSinIva - ValorCosto) < 0) negativos"
        ),
        metric_id="utilidad_bruta",
    )
    add(
        category="customer",
        question=(
            "¿Cuántos clientes compraron en al menos tres documentos en la "
            "sucursal FED en noviembre de 2024?"
        ),
        comparison="integer",
        sql=(
            "SELECT COUNT(*) AS valor FROM (SELECT TercerosID "
            "FROM banco_datos WHERE (Fecha >= '2024-11-01' AND Fecha < '2024-12-01') "
            "AND DocumentosCodigo = 'FED' AND TercerosID IS NOT NULL "
            "AND NumeroDocumento IS NOT NULL "
            f"AND {_EXCLUSIONS} GROUP BY TercerosID "
            "HAVING COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) >= 3"
            ") frecuentes"
        ),
        metric_id="clientes_frecuentes",
    )
    add(
        category="customer",
        question=(
            "¿Cuál es el conjunto anonimizado de clientes que compraron en la "
            "sucursal FED en noviembre de 2024?"
        ),
        comparison="member_set",
        sql=(
            "SELECT DISTINCT CONVERT(varchar(64), "
            "HASHBYTES('SHA2_256', CAST(TercerosID AS varchar(64))), 2) AS clave "
            "FROM banco_datos WHERE (Fecha >= '2024-11-01' AND Fecha < '2024-12-01') "
            "AND DocumentosCodigo = 'FED' AND TercerosID IS NOT NULL "
            f"AND {_EXCLUSIONS}"
        ),
        metric_id="clientes_anonimizados",
    )
    add(
        category="branch_sales",
        question="¿Qué sucursales FED y FET tuvieron líneas en noviembre de 2024?",
        comparison="member_set",
        sql=(
            "SELECT DISTINCT DocumentosCodigo AS clave FROM banco_datos "
            "WHERE (Fecha >= '2024-11-01' AND Fecha < '2024-12-01') "
            "AND DocumentosCodigo IN ('FED', 'FET') "
            f"AND {_EXCLUSIONS}"
        ),
        metric_id="sucursales_con_lineas",
    )
    special_refusals = (
        (
            "¿Cuántos productos tuvieron utilidad bruta negativa por marca en noviembre de 2024?",
            "unsupported",
        ),
        (
            "¿Cuántos clientes compraron en al menos dos documentos por vendedor en noviembre de 2024?",
            "unsupported",
        ),
        (
            "¿Cuál es el conjunto anonimizado de clientes por marca en noviembre de 2024?",
            "unsupported",
        ),
        (
            "¿Cuántos productos tuvieron utilidad bruta negativa con IVA en noviembre de 2024?",
            "unsupported",
        ),
    )
    for question, failure in special_refusals:
        add(
            category="refusal",
            question=question,
            comparison=failure,
            expect_failure=failure,
        )

    # 8 VAT/negative-filter variations: 7 supported + 1 refusal.
    add(
        category="sales_history",
        question="Compara el IVA por marca de noviembre de 2024 contra noviembre de 2023.",
        comparison="grouped_pair",
        sql=_period_grouped_sql("tax", "brand"),
        metric_id=_METRIC_ID["tax"],
    )
    add(
        category="branch_sales",
        question=(
            "Compara la cantidad neta vendida por proveedor entre FED y FET "
            "en noviembre de 2024."
        ),
        comparison="grouped_pair",
        sql=_branch_grouped_sql("quantity", "supplier"),
        metric_id=_METRIC_ID["quantity"],
    )
    add(
        category="customer",
        question=(
            "Compara los clientes distintos por categoría de noviembre de 2024 "
            "contra noviembre de 2023."
        ),
        comparison="grouped_pair",
        sql=_period_grouped_sql("customers", "category"),
        metric_id=_METRIC_ID["customers"],
    )
    add(
        category="invoices",
        question=(
            "Compara el número de facturas por vendedor entre FED y FET "
            "en noviembre de 2024."
        ),
        comparison="grouped_pair",
        sql=_branch_grouped_sql("invoices", "vendor"),
        metric_id=_METRIC_ID["invoices"],
    )
    add(
        category="returns",
        question=(
            "Compara las ventas sin IVA sin devoluciones por marca entre FED y FET "
            "en noviembre de 2024."
        ),
        comparison="grouped_pair",
        sql=_branch_grouped_sql(
            "sales_sin",
            "brand",
            filters=_filters_sql(quantity_ge=True),
        ),
        metric_id=_METRIC_ID["sales_sin"],
    )
    add(
        category="returns",
        question=(
            "Compara las ventas sin IVA con cantidades positivas por marca entre "
            "FED y FET en noviembre de 2024."
        ),
        comparison="grouped_pair",
        sql=_branch_grouped_sql(
            "sales_sin",
            "brand",
            filters=_filters_sql(quantity_gt=True),
        ),
        metric_id=_METRIC_ID["sales_sin"],
    )
    add(
        category="supplier_brand",
        question=(
            "Compara las ventas con IVA de la marca SIKA por categoría de "
            "noviembre de 2024 contra noviembre de 2023."
        ),
        comparison="grouped_pair",
        sql=_period_grouped_sql(
            "sales_con",
            "category",
            filters=_filters_sql(brand="SIKA"),
        ),
        metric_id=_METRIC_ID["sales_con"],
    )
    add(
        category="refusal",
        question=(
            "Compara las ventas sin IVA y con IVA por marca de noviembre de 2024 "
            "contra noviembre de 2023."
        ),
        comparison="unsupported",
        expect_failure="unsupported",
    )

    # 8 independent near-miss holdout refusals.
    near_misses = (
        ("Ventas sin IVA por empleado en noviembre de 2024", "unsupported"),
        (
            "Compara las ventas por bodega entre FED y FET en noviembre de 2024",
            "unsupported",
        ),
        (
            "Compara las ventas por subcategoría entre FED y FET en noviembre de 2024",
            "unsupported",
        ),
        (
            "Compara las ventas por semana entre FED y FET en noviembre de 2024",
            "unsupported",
        ),
        (
            "Compara las ventas por marca por proveedor entre FED y FET en noviembre de 2024",
            "unsupported",
        ),
        (
            "Ventas sin IVA de la sucursal Bodega Norte en noviembre de 2024",
            "unsupported",
        ),
        ("Ventas sin IVA en noviembre de 2024 con descuento", "unsupported"),
        ("Ventas sin IVA de cada factura en noviembre de 2024", "unsupported"),
    )
    for question, failure in near_misses:
        add(
            category="refusal",
            question=question,
            comparison=failure,
            expect_failure=failure,
        )

    assert len(items) == 160, len(items)
    return items
