"""J3 open-AR reads for the read-only cartera display.

Source: ``VCarCarteraCliente`` (verified live: exposes TercerosID,
identificacion, names, cupo and doc-level ``SaldoCartera``). Everything
here is read-only SELECT over the live ERP (R15/R18): nothing is written,
nothing is persisted in Magento, and the response contains no phone,
cost, or margin column — NIT/name are display fields for the member's
own account or the platform-admin view, never log payload.
"""

from __future__ import annotations


def build_cartera_header_sql() -> str:
    """One tercero's identity/cupo header, even with no AR history."""
    from business_analyzer.core.j3system_sales_warehouse import qualified_j3_table

    terceros = qualified_j3_table("AdmTerceros")
    ciudad = qualified_j3_table("AdmCiudad")
    return f"""
SELECT TOP 1
    t.TercerosID AS terceros_id,
    t.TercerosIdentificacion AS identificacion,
    t.TercerosDv AS identificacion_dv,
    t.TercerosNombres AS nombres,
    c.CiudadNombre AS ciudad,
    t.TercerosCupoCredito AS cupo
FROM {terceros} t
LEFT JOIN {ciudad} c ON c.CiudadID = t.CiudadID
WHERE t.TercerosID = %s
""".strip()


def build_cartera_docs_sql() -> str:
    """Open documents for ONE tercero, oldest due date first."""
    view = _view()
    return f"""
SELECT
    v.DocumentosCodigo AS documentos_codigo,
    v.NumeroFactura AS numero_factura,
    v.Fecha AS fecha,
    v.FechaVence AS fecha_vence,
    CAST(v.ValorCartera AS DECIMAL(18, 2)) AS valor,
    CAST(v.SaldoCartera AS DECIMAL(18, 2)) AS saldo
FROM {view} v
WHERE v.TercerosID = %s
  AND v.SaldoCartera > 0
ORDER BY v.FechaVence, v.Fecha, v.NumeroDocto
""".strip()


def build_cartera_credit_balances_sql() -> str:
    """Credit notes / customer credit balances (negative ``SaldoCartera``).

    ``VCarCarteraCliente`` includes negative rows (DVE credit notes and
    similar) that reduce the customer's net open balance. They are read
    separately so the open-invoice list stays invoice-only while the
    summary can net them against the credit limit and rotation base.
    """
    view = _view()
    return f"""
SELECT
    v.DocumentosCodigo AS documentos_codigo,
    v.NumeroFactura AS numero_factura,
    v.Fecha AS fecha,
    v.FechaVence AS fecha_vence,
    CAST(v.ValorCartera AS DECIMAL(18, 2)) AS valor,
    CAST(v.SaldoCartera AS DECIMAL(18, 2)) AS saldo
FROM {view} v
WHERE v.TercerosID = %s
  AND v.SaldoCartera < 0
ORDER BY v.FechaVence, v.Fecha, v.NumeroDocto
""".strip()


def build_cartera_credit_sales_sql() -> str:
    """Gross credit sales over the trailing 365 days for one tercero.

    ``v_banco_facturas`` carries invoice-level ``DiasCredito``. Only
    commercial invoice series are included; ``DiasCredito > 0`` identifies
    credit sales. Sales use ``TotalMasIva`` so they share the IVA-inclusive
    basis of ``VCarCarteraCliente.ValorCartera``. Returns are not available
    as credit-only rows in this view, so the result is gross of returns.
    The reference date is bound, never interpolated.
    """
    from business_analyzer.core.database import qualified_sb_table
    from depotru_kernel.documents import commercial_invoice_sql_in_list

    sales = qualified_sb_table("v_banco_facturas")
    codes = commercial_invoice_sql_in_list()
    return f"""
SELECT
    SUM(CASE WHEN f.DiasCredito > 0 THEN f.TotalMasIva ELSE 0 END) AS credit_sales_365,
    SUM(f.TotalMasIva) AS total_sales_365,
    COUNT(CASE WHEN f.DiasCredito > 0 THEN 1 END) AS credit_invoice_count_365,
    COUNT(*) AS invoice_count_365
FROM {sales} f
WHERE f.TercerosID = %s
  AND f.Fecha >= DATEADD(DAY, -364, CAST(%s AS DATE))
  AND f.Fecha <= CAST(%s AS DATE)
  AND f.DocumentosCodigo IN ({codes})
""".strip()


def build_cartera_summary_sql(max_rows: int) -> str:
    """Client-grain open-AR summary across ALL tercero, biggest debt first.

    ``max_rows`` must already be a validated positive int (TOP literal,
    never a bound string). Buckets mirror ``banco_cartera``: corriente
    (not yet due), then 30/60/90/120/360 and >360 days overdue, computed
    against the bound Bogotá business date (the response ``as_of``) so bucket
    boundaries cannot drift around midnight. Documents without a due date go
    to ``sin_vencimiento`` instead of disappearing from the bucket totals.
    """
    view = _view()
    top = int(max_rows)
    return f"""
SELECT TOP {top}
    v.TercerosID AS terceros_id,
    v.TercerosIdentificacion AS identificacion,
    MIN(v.TercerosNombres) AS nombres,
    MAX(v.TercerosCupoCredito) AS cupo,
    COUNT(*) AS documents,
    SUM(CAST(v.SaldoCartera AS DECIMAL(18, 2))) AS open_total,
    SUM(CASE WHEN DATEDIFF(DAY, v.FechaVence, d.as_of) <= 0
             THEN CAST(v.SaldoCartera AS DECIMAL(18, 2)) ELSE 0 END) AS corriente,
    SUM(CASE WHEN DATEDIFF(DAY, v.FechaVence, d.as_of) BETWEEN 1 AND 30
             THEN CAST(v.SaldoCartera AS DECIMAL(18, 2)) ELSE 0 END) AS vencido_30,
    SUM(CASE WHEN DATEDIFF(DAY, v.FechaVence, d.as_of) BETWEEN 31 AND 60
             THEN CAST(v.SaldoCartera AS DECIMAL(18, 2)) ELSE 0 END) AS vencido_60,
    SUM(CASE WHEN DATEDIFF(DAY, v.FechaVence, d.as_of) BETWEEN 61 AND 90
             THEN CAST(v.SaldoCartera AS DECIMAL(18, 2)) ELSE 0 END) AS vencido_90,
    SUM(CASE WHEN DATEDIFF(DAY, v.FechaVence, d.as_of) BETWEEN 91 AND 120
             THEN CAST(v.SaldoCartera AS DECIMAL(18, 2)) ELSE 0 END) AS vencido_120,
    SUM(CASE WHEN DATEDIFF(DAY, v.FechaVence, d.as_of) BETWEEN 121 AND 360
             THEN CAST(v.SaldoCartera AS DECIMAL(18, 2)) ELSE 0 END) AS vencido_360,
    SUM(CASE WHEN DATEDIFF(DAY, v.FechaVence, d.as_of) > 360
             THEN CAST(v.SaldoCartera AS DECIMAL(18, 2)) ELSE 0 END) AS vencido_superior,
    SUM(CASE WHEN v.FechaVence IS NULL
             THEN CAST(v.SaldoCartera AS DECIMAL(18, 2)) ELSE 0 END) AS sin_vencimiento,
    COUNT(CASE WHEN v.FechaVence IS NULL THEN 1 END) AS sin_vencimiento_count
FROM {view} v
CROSS JOIN (SELECT CAST(%s AS DATE) AS as_of) d
WHERE v.SaldoCartera > 0
GROUP BY v.TercerosID, v.TercerosIdentificacion
ORDER BY open_total DESC
""".strip()


def _view() -> str:
    from business_analyzer.core.j3system_sales_warehouse import qualified_j3_table

    view: str = qualified_j3_table("VCarCarteraCliente")
    return view
