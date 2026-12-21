"""R31 independent acceptance questions: relative periods, VAT variants,
filtered groups, names, default VAT comparisons, and near-miss refusals.

Reference SQL is written independently from the deterministic SQL writer.
All supported references run against SQL Server; refusals carry no SQL.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

_SURFACES = ["engine", "vanna_http", "bff_http", "inbox_http"]
_EXCLUSIONS = "DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')"
_INVOICES = "DocumentosCodigo IN ('FED', 'FEF', 'FET')"


def _business_today() -> date:
    return datetime.now(ZoneInfo("America/Bogota")).date()


def _q(
    qid: str,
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
        "id": f"r31-{qid}",
        "category": category,
        "question": question,
        "surfaces": list(_SURFACES),
        "reference_sql": sql.strip() if isinstance(sql, str) else None,
        "comparison": comparison,
        "metric_id": metric_id,
        "expect_failure": expect_failure,
        "expected_phrases": None,
        "notes": notes or "R31 independent acceptance set.",
        "execute_reference": comparison
        in {
            "decimal_sum",
            "integer",
            "ratio",
            "percentage",
            "pair",
            "grouped",
            "ranking",
        }
        and isinstance(sql, str),
    }


def _scalar(expr: str, where: str) -> str:
    return (
        f"SELECT CAST(SUM({expr}) AS decimal(18, 2)) AS valor "
        f"FROM banco_datos WHERE {where} AND {_EXCLUSIONS}"
    )


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    start = date(year, month, 1)
    end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return start.isoformat(), end.isoformat()


def _month_pred(year: int, month: int) -> str:
    start, end = _month_bounds(year, month)
    return f"(Fecha >= '{start}' AND Fecha < '{end}')"


def _rel_year() -> tuple[str, str]:
    today = _business_today()
    return f"{today.year:04d}-01-01", (today + timedelta(days=1)).isoformat()


def _rel_month() -> tuple[str, str]:
    today = _business_today()
    start = f"{today.year:04d}-{today.month:02d}-01"
    return start, (today + timedelta(days=1)).isoformat()


def _rel_prev_month() -> tuple[str, str]:
    today = _business_today()
    first_this = date(today.year, today.month, 1)
    last_prev = first_this - timedelta(days=1)
    return last_prev.replace(day=1).isoformat(), first_this.isoformat()


def _rel_last_days(days: int) -> tuple[str, str]:
    today = _business_today()
    return (today - timedelta(days=days - 1)).isoformat(), (
        today + timedelta(days=1)
    ).isoformat()


def _group_sql(
    key_expr: str,
    value_expr: str,
    where: str,
    *,
    group_expr: str,
    order: str | None = None,
    top: int | None = None,
    key_alias: str = "clave",
    extra_null_guard: str | None = None,
) -> str:
    top_sql = f"TOP {top} " if top else ""
    where_parts = [where]
    if extra_null_guard:
        where_parts.append(extra_null_guard)
    where_parts.append(_EXCLUSIONS)
    where_sql = " AND ".join(where_parts)
    order_sql = order or f"{group_expr} ASC"
    return (
        f"SELECT {top_sql}{key_expr} AS {key_alias}, "
        f"CAST({value_expr} AS decimal(18, 2)) AS valor "
        f"FROM banco_datos WHERE {where_sql} GROUP BY {group_expr} "
        f"ORDER BY {order_sql}"
    )


def _rank_sql(
    key_expr: str,
    value_expr: str,
    where: str,
    *,
    group_expr: str,
    top: int,
    direction: str,
    null_guard: str,
) -> str:
    return (
        f"SELECT TOP {top} {key_expr} AS clave, "
        f"CAST({value_expr} AS decimal(18, 2)) AS valor "
        f"FROM banco_datos WHERE {where} AND {null_guard} AND {_EXCLUSIONS} "
        f"GROUP BY {group_expr} ORDER BY valor {direction}, clave ASC"
    )


def r31_questions() -> list[dict[str, Any]]:
    nov = _month_pred(2026, 11)
    oct = _month_pred(2026, 10)
    nov_2025 = _month_pred(2025, 11)
    nov_2024 = _month_pred(2024, 11)
    year_start, year_end = _rel_year()
    month_start, month_end = _rel_month()
    prev_start, prev_end = _rel_prev_month()
    last_start, last_end = _rel_last_days(30)
    year_pred = f"Fecha >= '{year_start}' AND Fecha < '{year_end}'"
    month_pred = f"Fecha >= '{month_start}' AND Fecha < '{month_end}'"
    prev_pred = f"Fecha >= '{prev_start}' AND Fecha < '{prev_end}'"
    last_pred = f"Fecha >= '{last_start}' AND Fecha < '{last_end}'"

    items: list[dict[str, Any]] = []

    # 8 relative-period questions.
    items.extend(
        [
            _q(
                "rel-year-sales",
                "sales_history",
                "Ventas sin IVA de este año",
                "decimal_sum",
                sql=_scalar("TotalSinIva", year_pred),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "rel-month-sales",
                "sales_history",
                "Ventas con IVA de este mes",
                "decimal_sum",
                sql=_scalar("TotalMasIva", month_pred),
                metric_id="ventas_con_iva",
            ),
            _q(
                "rel-prev-sales",
                "sales_history",
                "Ventas sin IVA del mes pasado",
                "decimal_sum",
                sql=_scalar("TotalSinIva", prev_pred),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "rel-year-profit",
                "profitability",
                "Utilidad bruta de este año",
                "decimal_sum",
                sql=_scalar("TotalSinIva - ValorCosto", year_pred),
                metric_id="utilidad_bruta",
            ),
            _q(
                "rel-prev-profit",
                "profitability",
                "Utilidad bruta del mes pasado",
                "decimal_sum",
                sql=_scalar("TotalSinIva - ValorCosto", prev_pred),
                metric_id="utilidad_bruta",
            ),
            _q(
                "rel-last30-sales",
                "sales_history",
                "Ventas sin IVA de los últimos 30 días",
                "grouped",
                sql=_group_sql(
                    "CONVERT(varchar(10), Fecha, 120)",
                    "SUM(TotalSinIva)",
                    last_pred,
                    group_expr="CONVERT(varchar(10), Fecha, 120)",
                    order="CONVERT(varchar(10), Fecha, 120) ASC",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "rel-year-vendor",
                "branch_sales",
                "Ventas sin IVA de este año por vendedor",
                "grouped",
                sql=_group_sql(
                    "COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')",
                    "SUM(TotalSinIva)",
                    year_pred,
                    group_expr="COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "rel-month-brand",
                "supplier_brand",
                "Ventas sin IVA de este mes por marca",
                "grouped",
                sql=_group_sql(
                    "marca",
                    "SUM(TotalSinIva)",
                    month_pred,
                    group_expr="marca",
                ),
                metric_id="ventas_sin_iva",
            ),
        ]
    )

    # 12 VAT / metric / filter questions.
    credit_case = "CASE WHEN DiasCredito = 0 THEN 'Contado' ELSE 'Credito' END"
    items.extend(
        [
            _q(
                "credit-sin",
                "sales_history",
                "Ventas sin IVA a crédito vs contado en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    credit_case,
                    "SUM(TotalSinIva)",
                    nov,
                    group_expr=credit_case,
                    order=f"{credit_case} ASC",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "credit-con",
                "sales_history",
                "Ventas con IVA a crédito vs contado en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    credit_case,
                    "SUM(TotalMasIva)",
                    nov,
                    group_expr=credit_case,
                    order=f"{credit_case} ASC",
                ),
                metric_id="ventas_con_iva",
            ),
            _q(
                "credit-profit",
                "profitability",
                "Utilidad bruta a crédito vs contado en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    credit_case,
                    "SUM(TotalSinIva - ValorCosto)",
                    nov,
                    group_expr=credit_case,
                    order=f"{credit_case} ASC",
                ),
                metric_id="utilidad_bruta",
            ),
            _q(
                "product-units-brand",
                "product_category",
                "Cantidad de productos vendidos por marca en noviembre de 2026",
                "grouped",
                sql=_group_sql("marca", "SUM(Cantidad)", nov, group_expr="marca"),
                metric_id="cantidad_neta",
            ),
            _q(
                "venda-sika-sin",
                "supplier_brand",
                "Ventas sin IVA de la marca SIKA en noviembre de 2026",
                "decimal_sum",
                sql=_scalar(
                    "TotalSinIva",
                    f"{nov} AND UPPER(LTRIM(RTRIM(marca))) = 'SIKA'",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "venda-sika-con",
                "supplier_brand",
                "Ventas con IVA de la marca SIKA en noviembre de 2026",
                "decimal_sum",
                sql=_scalar(
                    "TotalMasIva",
                    f"{nov} AND UPPER(LTRIM(RTRIM(marca))) = 'SIKA'",
                ),
                metric_id="ventas_con_iva",
            ),
            _q(
                "branch-brand-filter",
                "branch_sales",
                "Ventas sin IVA de Calle 5 de la marca SIKA en noviembre de 2026",
                "decimal_sum",
                sql=_scalar(
                    "TotalSinIva",
                    f"{nov} AND DocumentosCodigo = 'FET' "
                    "AND UPPER(LTRIM(RTRIM(marca))) = 'SIKA'",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "category-filter",
                "product_category",
                "Ventas sin IVA de la categoría CEMENTO GRIS en noviembre de 2026",
                "decimal_sum",
                sql=_scalar(
                    "TotalSinIva",
                    f"{nov} AND UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) = 'CEMENTO GRIS'",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "ticket-sin-r31",
                "invoices",
                "Ticket promedio sin IVA en noviembre de 2026",
                "ratio",
                sql=(
                    "SELECT CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS numerador, "
                    "COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS denominador "
                    f"FROM banco_datos WHERE {nov} AND {_INVOICES} "
                    f"AND NumeroDocumento IS NOT NULL AND {_EXCLUSIONS}"
                ),
                metric_id="ticket_sin_iva",
            ),
            _q(
                "weighted-margin-r31",
                "profitability",
                "Margen bruto ponderado de noviembre de 2026",
                "percentage",
                sql=(
                    "SELECT CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 4)) AS numerador, "
                    "CAST(SUM(TotalSinIva) AS decimal(18, 4)) AS denominador "
                    f"FROM banco_datos WHERE {nov} AND {_EXCLUSIONS}"
                ),
                metric_id="margen_bruto",
            ),
            _q(
                "cost-nov-r31",
                "profitability",
                "Costo de ventas del Almacén Principal en noviembre de 2026",
                "decimal_sum",
                sql=_scalar("ValorCosto", f"{nov} AND DocumentosCodigo = 'FED'"),
                metric_id="costo",
            ),
            _q(
                "quantity-nov-r31",
                "sales_history",
                "Cantidad neta vendida en noviembre de 2026",
                "decimal_sum",
                sql=_scalar("Cantidad", nov),
                metric_id="cantidad_neta",
            ),
        ]
    )

    # 18 filtered groups and rankings with names alongside codes.
    items.extend(
        [
            _q(
                "group-vendor-nov",
                "branch_sales",
                "Ventas sin IVA por vendedor en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    "COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')",
                    "SUM(TotalSinIva)",
                    nov,
                    group_expr="COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "group-product-nov",
                "product_category",
                "Ventas sin IVA por producto en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    "ArticulosCodigo",
                    "SUM(TotalSinIva)",
                    nov,
                    group_expr="ArticulosCodigo",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "group-customer-nov",
                "customer",
                "Ventas sin IVA por cliente en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    "TercerosID",
                    "SUM(TotalSinIva)",
                    nov,
                    group_expr="TercerosID",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "group-brand-nov",
                "supplier_brand",
                "Ventas sin IVA por marca en noviembre de 2026",
                "grouped",
                sql=_group_sql("marca", "SUM(TotalSinIva)", nov, group_expr="marca"),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "group-supplier-nov",
                "supplier_brand",
                "Ventas sin IVA por proveedor en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    "UPPER(LTRIM(RTRIM(proveedor)))",
                    "SUM(TotalSinIva)",
                    nov,
                    group_expr="UPPER(LTRIM(RTRIM(proveedor)))",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "group-category-nov",
                "product_category",
                "Ventas sin IVA por categoría en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    "categoria", "SUM(TotalSinIva)", nov, group_expr="categoria"
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "group-branch-nov",
                "branch_sales",
                "Ventas sin IVA por sucursal en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    "DocumentosCodigo",
                    "SUM(TotalSinIva)",
                    nov,
                    group_expr="DocumentosCodigo",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "group-vendor-fet",
                "branch_sales",
                "Ventas sin IVA por vendedor en Calle 5 en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    "COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')",
                    "SUM(TotalSinIva)",
                    f"{nov} AND DocumentosCodigo = 'FET'",
                    group_expr="COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "group-brand-sika",
                "supplier_brand",
                "Ventas sin IVA por marca de la categoría CEMENTO GRIS en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    "marca",
                    "SUM(TotalSinIva)",
                    f"{nov} AND UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) = 'CEMENTO GRIS'",
                    group_expr="marca",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "rank-product-sales",
                "product_category",
                "¿Cuáles son los cinco productos con mayor venta sin IVA en octubre de 2026?",
                "ranking",
                sql=_rank_sql(
                    "ArticulosCodigo",
                    "SUM(TotalSinIva)",
                    oct,
                    group_expr="ArticulosCodigo",
                    top=5,
                    direction="DESC",
                    null_guard="ArticulosCodigo IS NOT NULL",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "rank-product-profit",
                "product_category",
                "¿Cuáles son los tres productos con menor utilidad bruta en octubre de 2026?",
                "ranking",
                sql=_rank_sql(
                    "ArticulosCodigo",
                    "SUM(TotalSinIva - ValorCosto)",
                    oct,
                    group_expr="ArticulosCodigo",
                    top=3,
                    direction="ASC",
                    null_guard="ArticulosCodigo IS NOT NULL",
                ),
                metric_id="utilidad_bruta",
            ),
            _q(
                "rank-category-sales",
                "product_category",
                "¿Cuáles fueron las tres categorías con mayor venta sin IVA en octubre de 2026?",
                "ranking",
                sql=_rank_sql(
                    "UPPER(LTRIM(RTRIM(categoria)))",
                    "SUM(TotalSinIva)",
                    oct,
                    group_expr="UPPER(LTRIM(RTRIM(categoria)))",
                    top=3,
                    direction="DESC",
                    null_guard="NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "rank-vendor-sales",
                "branch_sales",
                "¿Cuáles son los cinco vendedores con mayor venta con IVA en octubre de 2026?",
                "ranking",
                sql=_rank_sql(
                    "CONVERT(varchar(40), vendedor_codigo)",
                    "SUM(TotalMasIva)",
                    oct,
                    group_expr="CONVERT(varchar(40), vendedor_codigo)",
                    top=5,
                    direction="DESC",
                    null_guard="NULLIF(LTRIM(RTRIM(CONVERT(varchar(40), vendedor_codigo))), '') IS NOT NULL",
                ),
                metric_id="ventas_con_iva",
            ),
            _q(
                "rank-customer-sales",
                "customer",
                "¿Cuáles son los cinco clientes con mayor venta con IVA en octubre de 2026?",
                "ranking",
                sql=_rank_sql(
                    "TercerosID",
                    "SUM(TotalMasIva)",
                    oct,
                    group_expr="TercerosID",
                    top=5,
                    direction="DESC",
                    null_guard="TercerosID IS NOT NULL",
                ),
                metric_id="ventas_con_iva",
            ),
            _q(
                "rank-brand-sales",
                "supplier_brand",
                "¿Cuáles son las cinco marcas con mayor venta sin IVA en octubre de 2026?",
                "ranking",
                sql=_rank_sql(
                    "marca",
                    "SUM(TotalSinIva)",
                    oct,
                    group_expr="marca",
                    top=5,
                    direction="DESC",
                    null_guard="NULLIF(LTRIM(RTRIM(marca)), '') IS NOT NULL",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "rank-supplier-sales",
                "supplier_brand",
                "¿Cuáles son los cinco proveedores con menor venta sin IVA en octubre de 2026?",
                "ranking",
                sql=_rank_sql(
                    "proveedor",
                    "SUM(TotalSinIva)",
                    oct,
                    group_expr="proveedor",
                    top=5,
                    direction="ASC",
                    null_guard="proveedor IS NOT NULL",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "rank-product-units",
                "product_category",
                "¿Cuáles son los cinco productos con mayor cantidad vendida en octubre de 2026?",
                "ranking",
                sql=_rank_sql(
                    "ArticulosCodigo",
                    "SUM(Cantidad)",
                    oct,
                    group_expr="ArticulosCodigo",
                    top=5,
                    direction="DESC",
                    null_guard="ArticulosCodigo IS NOT NULL",
                ),
                metric_id="cantidad_neta",
            ),
            _q(
                "group-vendor-con",
                "branch_sales",
                "Ventas con IVA por vendedor en noviembre de 2026",
                "grouped",
                sql=_group_sql(
                    "COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')",
                    "SUM(TotalMasIva)",
                    nov,
                    group_expr="COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')",
                ),
                metric_id="ventas_con_iva",
            ),
        ]
    )

    # 8 comparisons without stated VAT basis default to with VAT.
    def pair_expr(expr: str) -> str:
        return (
            "SELECT "
            f"CAST(SUM(CASE WHEN {nov_2025} THEN {expr} ELSE 0 END) AS decimal(18, 2)) AS valor_a, "
            f"CAST(SUM(CASE WHEN {nov_2024} THEN {expr} ELSE 0 END) AS decimal(18, 2)) AS valor_b "
            f"FROM banco_datos WHERE (({nov_2025}) OR ({nov_2024})) AND {_EXCLUSIONS}"
        )

    def branch_pair_expr(expr: str) -> str:
        return (
            "SELECT "
            f"CAST(SUM(CASE WHEN DocumentosCodigo = 'FED' THEN {expr} END) AS decimal(18, 2)) AS valor_a, "
            f"CAST(SUM(CASE WHEN DocumentosCodigo = 'FET' THEN {expr} END) AS decimal(18, 2)) AS valor_b "
            f"FROM banco_datos WHERE {nov} AND DocumentosCodigo IN ('FED', 'FET') AND {_EXCLUSIONS}"
        )

    items.extend(
        [
            _q(
                "cmp-default-sales",
                "sales_history",
                "Compara ventas de noviembre de 2025 contra noviembre de 2024",
                "pair",
                sql=pair_expr("TotalMasIva"),
                metric_id="ventas_con_iva",
            ),
            _q(
                "cmp-default-branch-sales",
                "branch_sales",
                "Compara ventas de noviembre de 2026 entre Almacén Principal y Calle 5",
                "pair",
                sql=branch_pair_expr("TotalMasIva"),
                metric_id="ventas_con_iva",
            ),
            _q(
                "cmp-sin-sales",
                "sales_history",
                "Compara ventas sin IVA de noviembre de 2025 contra noviembre de 2024",
                "pair",
                sql=pair_expr("TotalSinIva"),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "cmp-sin-branch",
                "branch_sales",
                "Compara ventas sin IVA de noviembre de 2026 entre Almacén Principal y Calle 5",
                "pair",
                sql=branch_pair_expr("TotalSinIva"),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "cmp-default-profit",
                "profitability",
                "Compara utilidad bruta de noviembre de 2025 contra noviembre de 2024",
                "pair",
                sql=pair_expr("TotalSinIva - ValorCosto"),
                metric_id="utilidad_bruta",
            ),
            _q(
                "cmp-default-tax",
                "sales_history",
                "Compara IVA de noviembre de 2025 contra noviembre de 2024",
                "pair",
                sql=pair_expr("TotalMasIva - TotalSinIva"),
                metric_id="iva",
            ),
            _q(
                "cmp-default-quantity",
                "sales_history",
                "Compara cantidad neta vendida de noviembre de 2025 contra noviembre de 2024",
                "pair",
                sql=pair_expr("Cantidad"),
                metric_id="cantidad_neta",
            ),
            _q(
                "cmp-default-cost-branch",
                "branch_sales",
                "Compara costo de noviembre de 2026 entre Almacén Principal y Calle 5",
                "pair",
                sql=branch_pair_expr("ValorCosto"),
                metric_id="costo",
            ),
        ]
    )

    # 18 near-miss refusals: stray qualifiers, second grouping/period, conflicts.
    unsupported_questions = (
        ("stray-warehouse", "Ventas por bodega en noviembre de 2025"),
        ("stray-week", "Ventas por semana en noviembre de 2025"),
        ("stray-subcategory", "Ventas por subcategoría en noviembre de 2025"),
        ("two-periods-this-last", "Ventas de este mes con el mes pasado"),
        ("stray-month", "Ventas de este año en marzo por marca"),
        ("stray-place", "Ventas por marca en la sede norte en noviembre de 2025"),
        ("two-groups", "Ventas por marca por vendedor en noviembre de 2025"),
        ("percent-unsupported", "Porcentaje de ventas por marca en noviembre de 2025"),
        ("vendor-and-brand", "Ventas por vendedor y marca en noviembre de 2025"),
        ("trailing-month", "Ventas por vendedor en noviembre de 2025 y octubre"),
        (
            "brand-or-supplier",
            "Ventas sin IVA de la marca SIKA o del proveedor ACME en octubre de 2025",
        ),
        (
            "brand-and-brand",
            "Ventas sin IVA de la marca SIKA y de la marca PINTUCO en octubre de 2025",
        ),
        ("cost-with-tax", "Costo sin IVA en noviembre de 2025"),
        ("product-individual", "Ventas sin IVA de cada factura en octubre de 2025"),
        ("discount-stray", "Ventas sin IVA en noviembre de 2025 sin descuentos"),
        (
            "credit-compare-stray",
            "Ventas sin IVA a crédito vs contado contra noviembre de 2025",
        ),
        ("otif-fixed", "OTIF de entregas por bodega en J3System en noviembre de 2024"),
        (
            "pyg-fixed",
            "PyG contable por clase PUC (ingresos, gastos, costos) en J3System en noviembre de 2024",
        ),
        (
            "dian-fixed",
            "Tasa de aceptación de factura electrónica DIAN por tipo de documento en noviembre de 2024",
        ),
        (
            "conversion-fixed",
            "Tasa de conversión de cotizaciones a factura por vendedor en J3System en noviembre de 2024",
        ),
        (
            "inventory-critical-fixed",
            "SKUs con inventario crítico y alta rotación en J3System en noviembre de 2024",
        ),
        (
            "returns-reconciliation-fixed",
            "Conciliación de devoluciones ERP vs banco_datos por categoría en noviembre de 2024",
        ),
        (
            "brand-pair-unsupported",
            "Comparación de ventas entre CEMEX y ACESCO en noviembre de 2025",
        ),
        ("margin-with-iva", "Margen bruto con IVA en octubre de 2025"),
    )
    for qid, question in unsupported_questions:
        if qid == "inventory-critical-fixed":
            items.append(
                _q(
                    qid,
                    "refusal",
                    question,
                    "unavailable",
                    expect_failure="missing",
                )
            )
        else:
            items.append(
                _q(
                    qid,
                    "refusal",
                    question,
                    "unsupported",
                    expect_failure="unsupported",
                )
            )
    items.extend(
        [
            _q(
                "month-group-single-month",
                "refusal",
                "Ventas sin IVA de cada mes en noviembre de 2026",
                "ambiguous",
                expect_failure="ambiguous",
            ),
            _q(
                "average-no-denominator",
                "refusal",
                "Promedio de ventas sin IVA en octubre de 2025",
                "ambiguous",
                expect_failure="ambiguous",
            ),
            _q(
                "ticket-stated-once",
                "refusal",
                "Ticket promedio mensual con IVA y sin IVA en octubre de 2025",
                "unsupported",
                expect_failure="unsupported",
            ),
        ]
    )

    supported = [
        item
        for item in items
        if item["comparison"] not in {"unsupported", "ambiguous", "unavailable"}
    ]
    refusals = len(items) - len(supported)
    assert len(supported) >= 40 and refusals >= 20, (len(supported), refusals)
    return items
