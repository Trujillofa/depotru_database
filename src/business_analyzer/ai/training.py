"""
Training module for AI package - Phase 1 (Core Business Patterns)

Contains schema training logic for Vanna AI.
This version includes 25 real-world examples based on actual database analysis.
"""

import csv
import json
import os
import re
from typing import List, Optional, Tuple

from business_analyzer.ai.sql_routing import SqlRoutingMixin
from business_analyzer.core.j3system_contabilidad import (
    build_contabilidad_pyg_clase_sql,
)
from business_analyzer.core.j3system_cotizacion_funnel import (
    build_cotizacion_funnel_by_vendor_sql,
)
from business_analyzer.core.j3system_critical_inventory import (
    build_critical_inventory_sql,
)
from business_analyzer.core.j3system_devoluciones_conciliacion import (
    build_devoluciones_by_category_sql,
)
from business_analyzer.core.j3system_factura_electronica import (
    build_factura_electronica_by_documento_sql,
)
from business_analyzer.core.j3system_otif import build_otif_by_warehouse_sql
from business_analyzer.core.j3system_sales_warehouse import (
    WAREHOUSE_CODES,
    build_one_warehouse_per_sale_sql,
    build_sales_by_warehouse_sql,
    build_sales_warehouse_detail_sql,
)
from depotru_kernel.documents import (
    CANONICAL_EXCLUDED_DOCUMENT_CODES,
    excluded_document_sql_in_list,
)

DOC_EXCLUSION_FILTER = f"DocumentosCodigo NOT IN ({excluded_document_sql_in_list()})"


def _insert_before_tail(sql: str, fragment: str) -> str:
    """Insert SQL fragment before GROUP/ORDER/HAVING/LIMIT tail clauses."""
    lower = sql.lower()
    positions = [
        pos
        for pos in (
            lower.find(" group by "),
            lower.find(" order by "),
            lower.find(" having "),
            lower.find(" limit "),
        )
        if pos != -1
    ]

    insert_at = min(positions) if positions else len(sql)
    head = sql[:insert_at].rstrip()
    tail = sql[insert_at:]

    if head.endswith(";"):
        head = head[:-1].rstrip()

    return f"{head} {fragment}{tail}"


def _is_literal_document_code_list(inner: str) -> bool:
    """True when NOT IN (...) holds only quoted literal codes (not a subquery)."""
    text = (inner or "").strip()
    if not text or re.search(r"\bselect\b", text, flags=re.IGNORECASE):
        return False
    return bool(
        re.fullmatch(
            r"(?:\s*'[^']*'\s*,)*\s*'[^']*'\s*",
            text,
        )
    )


def _ensure_document_exclusion(sql: str) -> str:
    """Ensure canonical exclusions without wiping other DocumentosCodigo filters.

    Literal ``NOT IN ('FV', ...)`` lists may gain missing canonical codes.
    Subquery ``NOT IN (SELECT ...)`` predicates are left completely unchanged;
    canonical codes are added as an independent AND/WHERE filter instead.
    """
    if not sql:
        return sql

    not_in_re = re.compile(
        r"(?P<col>(?:[\w\[\]\"]+\.)?DocumentosCodigo)\s+NOT\s+IN\s*"
        r"\((?P<inner>[^)]*)\)",
        flags=re.IGNORECASE,
    )
    required = {c.upper() for c in CANONICAL_EXCLUDED_DOCUMENT_CODES}

    def _merge_not_in(match: re.Match) -> str:
        inner = match.group("inner")
        # Never rewrite subquery / non-literal business exclusions into quotes.
        if not _is_literal_document_code_list(inner):
            return str(match.group(0))
        merged: list[str] = []
        seen: set[str] = set()
        for part in inner.split(","):
            code = part.strip().strip("'\"").upper()
            if code and code not in seen:
                seen.add(code)
                merged.append(code)
        for code in CANONICAL_EXCLUDED_DOCUMENT_CODES:
            cu = code.upper()
            if cu not in seen:
                seen.add(cu)
                merged.append(cu)
        rendered = ", ".join(f"'{c}'" for c in merged)
        return f"{match.group('col')} NOT IN ({rendered})"

    normalized_sql = not_in_re.sub(_merge_not_in, sql)

    if not re.search(r"\bbanco_datos\b", sql, flags=re.IGNORECASE):
        return normalized_sql

    def _has_full_canonical(text: str) -> bool:
        for match in not_in_re.finditer(text):
            inner = match.group("inner")
            if not _is_literal_document_code_list(inner):
                continue
            found = {
                p.strip().strip("'\"").upper()
                for p in inner.split(",")
                if p.strip().strip("'\"")
            }
            if required.issubset(found):
                return True
        return False

    if _has_full_canonical(normalized_sql):
        return normalized_sql

    if re.search(r"\bwhere\b", normalized_sql, flags=re.IGNORECASE):
        return _insert_before_tail(normalized_sql, f"AND {DOC_EXCLUSION_FILTER}")

    return _insert_before_tail(normalized_sql, f"WHERE {DOC_EXCLUSION_FILTER}")


def _is_valid_training_pair(question: str, sql: str) -> bool:
    """Validate a candidate (question, sql) pair for Vanna training."""
    if not question or not sql:
        return False

    sql_upper = sql.upper()
    return "SELECT" in sql_upper or "WITH" in sql_upper


def load_autoresearch_training_examples(file_path: str) -> List[Tuple[str, str]]:
    """
    Load external AutoResearch-generated NL→SQL examples.

    Supported formats:
    - .jsonl with keys like: question/sql, prompt/completion, nl/query
    - .tsv/.csv with two columns or named question/sql-like columns
    """
    if not file_path or not os.path.exists(file_path):
        return []

    extension = os.path.splitext(file_path)[1].lower()
    examples: List[Tuple[str, str]] = []

    question_keys = ["question", "prompt", "nl", "input", "query_text"]
    sql_keys = ["sql", "query", "completion", "target", "answer_sql"]

    if extension == ".jsonl":
        with open(file_path, "r", encoding="utf-8") as handle:
            for raw in handle:
                line = raw.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue

                question = ""
                sql = ""
                for key in question_keys:
                    value = item.get(key)
                    if isinstance(value, str) and value.strip():
                        question = value.strip()
                        break
                for key in sql_keys:
                    value = item.get(key)
                    if isinstance(value, str) and value.strip():
                        sql = value.strip()
                        break

                sql = _ensure_document_exclusion(sql)
                if _is_valid_training_pair(question, sql):
                    examples.append((question, sql))

    elif extension in {".tsv", ".csv"}:
        delimiter = "\t" if extension == ".tsv" else ","
        with open(file_path, "r", encoding="utf-8") as handle:
            reader = csv.reader(handle, delimiter=delimiter)
            rows = list(reader)

        if not rows:
            return []

        header = [cell.strip().lower() for cell in rows[0]]
        header_has_named_fields = any(key in header for key in question_keys + sql_keys)

        if header_has_named_fields:
            q_index = next(
                (i for i, col in enumerate(header) if col in question_keys), None
            )
            s_index = next((i for i, col in enumerate(header) if col in sql_keys), None)
            if q_index is None and s_index is not None and len(header) >= 2:
                q_index = 0 if s_index != 0 else 1
            if s_index is None and q_index is not None and len(header) >= 2:
                s_index = 0 if q_index != 0 else 1
            if q_index is not None and s_index is not None:
                for row in rows[1:]:
                    if max(q_index, s_index) >= len(row):
                        continue
                    question = row[q_index].strip()
                    sql = _ensure_document_exclusion(row[s_index].strip())
                    if _is_valid_training_pair(question, sql):
                        examples.append((question, sql))
        else:
            for row in rows:
                if len(row) < 2:
                    continue
                question = row[0].strip()
                sql = _ensure_document_exclusion(row[1].strip())
                if _is_valid_training_pair(question, sql):
                    examples.append((question, sql))

    return examples


def train_on_schema(vn, schema_name: str = "SmartBusiness"):
    """
    Train Vanna on database schema and business rules.

    Args:
        vn: Vanna instance to train
        schema_name: Name of the database schema
    """
    print(f"\nTraining on {schema_name} schema & rules...")

    # 1. DDL (Table Structure) - Complete schema with all fields
    vn.train(
        ddl="""
        CREATE TABLE banco_datos (
            Fecha DATE,
            TotalMasIva DECIMAL(18,2),
            TotalSinIva DECIMAL(18,2),
            ValorCosto DECIMAL(18,2),
            Cantidad INT,
            -- CUSTOMER fields
            TercerosNombres NVARCHAR(200),
            TercerosIdentificacion NVARCHAR(50),
            -- PRODUCT fields
            ArticulosNombre NVARCHAR(200),
            ArticulosCodigo NVARCHAR(50),
            ArticulosReferencia NVARCHAR(100),
            -- VENDOR/SELLER fields (use these for 'vendedor' queries)
            VendedorFactura NVARCHAR(200),
            vendedor_codigo NVARCHAR(50),
            VendedorAsignado NVARCHAR(200),
            -- DOCUMENT fields
            DocumentosCodigo NVARCHAR(10),
            NumeroDocumento INT,
            -- CLASSIFICATION fields (use for brand/category filtering)
            categoria NVARCHAR(100),
            subcategoria NVARCHAR(100),
            proveedor NVARCHAR(100),
            marca NVARCHAR(100),
            -- LOCATION fields
            departamento NVARCHAR(100),
            ciudad NVARCHAR(100)
        );
        """
    )

    # 2. Business Rules/Docs - Critical field mappings with REAL data
    vn.train(
        documentation="""
        SmartBusiness – Ferretería Sales Database (2022-2026, 1.4M+ records)

        =================================================================
        CRITICAL RULES (ALWAYS APPLY)
        =================================================================

        1. ALWAYS exclude test/cancelled docs:
           WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')

        2. Colombian number format: $1.234.567,89 (dots for thousands, comma for decimals)

        3. Date range: 2022-01-11 to 2026-04-15 (5 years of data)

        4. Negative values = Returns/cancellations (include unless filtering explicitly)

        =================================================================
        FIELD MAPPING - ESSENTIAL REFERENCE
        =================================================================

        CUSTOMER (Clientes):
        - TercerosNombres = Customer name (e.g., 'FERRETERIA MAGRETH S A S')
        - TercerosIdentificacion = Customer ID/NIT

        VENDOR/SELLER (Vendedores - NOT customers!):
        - VendedorFactura = Vendor name on receipt (e.g., 'CARLOS EFREY PASCUAS')
        - vendedor_codigo = Vendor code (e.g., '093', '106')
        - VendedorAsignado = Vendor for credit sales (e.g., '106-DIANA PATRICIA CULMA')

        PRODUCT (Productos):
        - ArticulosNombre = Product name (e.g., 'AMARRES PARA TEJA')
        - ArticulosCodigo = Product SKU/code
        - ArticulosReferencia = Reference code

        BRANCH / STORE / DOCUMENT TYPE (Sedes / Puntos de venta):
        - DocumentosCodigo identifies the store/invoice source for sales analysis.
        - SIKA CENTER is a branch/store, NOT a customer. Use DocumentosCodigo = 'FEF'.
        - CALLE 5 / DISTRIBUCIONES is a branch/store. Use DocumentosCodigo = 'FET'.
        - ALMACEN / PRINCIPAL is the main store. Use DocumentosCodigo = 'FED'.

        FINANCIAL (Financiero):
        - TotalMasIva = Revenue WITH tax (IVA) - "Facturación"
        - TotalSinIva = Revenue WITHOUT tax - "Ventas Netas"
        - ValorCosto = Cost/COGS - "Costo"
        - Cantidad = Quantity sold

        METRICS:
        - Profit (Ganancia) = TotalSinIva - ValorCosto
        - Margin % (Margen) = ((TotalSinIva - ValorCosto) / NULLIF(TotalSinIva, 0)) * 100
        - Tax/IVA = TotalMasIva - TotalSinIva

        CLASSIFICATION (Clasificación):
        - categoria = Product category (e.g., 'CEMENTO GRIS', 'HIERRO')
        - subcategoria = Product subcategory
        - proveedor = Products provider/brand (e.g., 'CEMEX', 'SIKA', 'ACESCO')
        - marca = Brand name

        LOCATION (Ubicación):
        - departamento = Colombian department (state)
        - ciudad = City

        TIME (Tiempo):
        - Fecha = Transaction date (YYYY-MM-DD format)
        - YEAR(Fecha) = Year
        - MONTH(Fecha) = Month (1-12)
        - DATEPART(QUARTER, Fecha) = Quarter (1-4)

        TEXT MATCHING RULES (IMPORTANT):
        - For brands/providers (e.g., CEMEX, ACESCO), prefer normalized matching:
          UPPER(LTRIM(RTRIM(COALESCE(proveedor, '')))) LIKE '%CEMEX%'
          OR UPPER(LTRIM(RTRIM(COALESCE(marca, '')))) LIKE '%CEMEX%'
          OR UPPER(LTRIM(RTRIM(COALESCE(ArticulosNombre, '')))) LIKE '%CEMEX%'
        - For categories like CEMENTO GRIS, avoid strict equality when possible.
          Prefer contains + normalization to tolerate spaces/variants:
          UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) LIKE '%CEMENTO%GRIS%'

        =================================================================
        REAL BUSINESS DATA REFERENCE (From 1.4M Records)
        =================================================================

        TOP 5 CATEGORIES (by revenue):
        1. CEMENTO GRIS - $45B (39,136 transactions)
        2. HIERRO - $45B (43,538 transactions)
        3. ZINC - $38B (32,656 transactions)
        4. PRODUCTOS SIKA - $27B (107,472 transactions)
        5. PERFIERIA - $23B (39,509 transactions)

        TOP 5 PROVIDERS/BRANDS (by revenue):
        1. (blank) - $81B
        2. CEMEX - $47B (cement)
        3. ACESCO - $43B (steel/iron)
        4. SIKA - $27B (construction chemicals)
        5. PAVCO - $17B (PVC pipes)

        TOP 5 VENDORS (by transaction count):
        1. CARLOS EFREY PASCUAS - 102,339 transactions, $17B revenue
        2. YULI ALEJANDRA HIGUERA - 91,165 transactions, $18B revenue
        3. ANDRES FELIPE VARGAS JOVEL - 80,086 transactions, $15B revenue
        4. AMELIA SOTELO NARVAEZ - 70,587 transactions, $13B revenue
        5. OSCAR IVAN POLANIA GARCIA - 67,366 transactions, $35B revenue

        TOP 5 CUSTOMERS (by revenue):
        1. FERRETERIA MAGRETH S A S - $12B (14,763 transactions)
        2. ONG FUNDACION GESTION SOCIAL D - $8B (3,266 transactions)
        3. FREDI TRUJILLO CULMA - $4.5B (12,932 transactions)
        4. FERRETERIA LA GRAN REBAJA DE C - $4.2B (4,624 transactions)
        5. GIL ANTONIO VARGAS MERCHAN - $4.2B (1,709 transactions)

        TOP 5 PRODUCTS (by quantity sold):
        1. AMARRES PARA TEJA - 1,583,732 units
        2. CEMENTO GRIS USO GENERAL CEMEX 50KG - 1,476,366 units
        3. ALAMBRE NEGRO RECOCIDO X KILO CONTINUO - 844,586 units
        4. ROLLO CORRUGADO X KG 1/4" SR NTC 2289 - 809,471 units
        5. CODO PRESION 90 1/2 T/PESADO - 779,063 units

        =================================================================
        COLOMBIAN BUSINESS TERMS (Español)
        =================================================================

        English → Spanish:
        - Revenue/Facturación = TotalMasIva (with IVA)
        - Net Sales/Ventas Netas = TotalSinIva (without IVA)
        - Cost/Costo = ValorCosto
        - Profit/Ganancia = TotalSinIva - ValorCosto
        - Margin/Margen = ((TotalSinIva - ValorCosto) / TotalSinIva) * 100
        - Customer/Cliente = TercerosNombres
        - Branch/Store/Sede/Punto de venta = DocumentosCodigo
        - Product/Producto = ArticulosNombre
        - Category/Categoría = categoria
        - Subcategory/Subcategoría = subcategoria
        - Provider/Proveedor = proveedor
        - Brand/Marca = marca
        - Vendor/Vendedor = VendedorFactura
        - Quantity/Cantidad = Cantidad
        - Date/Fecha = Fecha
        - Transaction/Transacción = DocumentosCodigo + NumeroDocumento

        AMBIGUITY RESOLUTION (IMPORTANT):
        - If user asks for "categoría", use categoria (not proveedor/marca).
        - If user asks for "marca" or "proveedor", search proveedor, marca, and product text when needed.
        - If user asks for "vendedor", use VendedorFactura / vendedor_codigo / VendedorAsignado.
        - If user asks for "cliente", use TercerosNombres (never vendor fields).
        - If user mentions "SIKA CENTER", treat it as a branch/store: use DocumentosCodigo = 'FEF', never TercerosNombres.
        - If user mentions "CALLE 5" or "DISTRIBUCIONES", treat it as a branch/store: use DocumentosCodigo = 'FET'.
        - If user asks brand sales "por almacén/bodega" (e.g. "ventas de SIKA por almacén"), group by banco_datos.AlmacenCodigo (FLO=Sika Center warehouse, BD6, SUR, …) with brand filter — NOT DocumentosCodigo branches.
        - If user asks brand sales at one warehouse (e.g. "ventas de SIKA en FLO"), filter banco_datos by AlmacenCodigo and brand — NOT J3System InvVentas.
        - If user asks brand sales "por sede/sucursal/documento" (e.g. "ventas de SIKA por documento"), group by DocumentosCodigo (FED/FEF/FET) with brand filter.
        - FLO = ALMACEN FLORENCIA, the physical warehouse/storage for Sika Center.
        - If user asks for "producto" or "artículo", use ArticulosNombre / ArticulosCodigo.

        NON-EXISTENT COLUMNS TO AVOID:
        - Do NOT use total_profit, profit_margin, revenue, customer_name, product_name, seller_name.
        - Always compute profit as TotalSinIva - ValorCosto.
        - Always compute margin as (TotalSinIva - ValorCosto) * 100.0 / NULLIF(TotalSinIva, 0).
        - Use TOP N for result limits in SQL Server, not LIMIT.

        =================================================================
        QUERY PATTERNS BY USE CASE
        =================================================================

        TOP N PATTERNS:
        - SELECT TOP N ... ORDER BY metric DESC
        - Always include metric (revenue, quantity, profit) for ranking

        TIME PERIOD FILTERS:
        - Current year: YEAR(Fecha) = YEAR(GETDATE())
        - Last 30 days: Fecha >= DATEADD(DAY, -30, GETDATE())
        - Last month: Fecha >= DATEADD(MONTH, -1, GETDATE())
        - Specific year: YEAR(Fecha) = 2025
        - Date range: Fecha BETWEEN '2025-01-01' AND '2025-12-31'

        AGGREGATION PATTERNS:
        - Revenue: SUM(TotalMasIva)
        - Net Revenue: SUM(TotalSinIva)
        - Cost: SUM(ValorCosto)
        - Profit: SUM(TotalSinIva - ValorCosto)
        - Quantity: SUM(Cantidad)
        - Document count: COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento))
        - Average invoice: group by DocumentosCodigo and NumeroDocumento first, then average the invoice totals. COUNT(*) on banco_datos counts lines.

        GROUPING PATTERNS:
        - By category: GROUP BY categoria
        - By month: GROUP BY YEAR(Fecha), MONTH(Fecha)
        - By customer: GROUP BY TercerosNombres
        - By product: GROUP BY ArticulosNombre
        - By vendor: GROUP BY VendedorFactura
        - By branch/store: GROUP BY DocumentosCodigo or filter exact branch code
        """
    )

    print("✓ Schema training complete!")


def train_on_j3system_schema(vn, schema_name: str = "J3System"):
    """
    Train Vanna on J3System ERP schema for sales-to-warehouse lookups.

    See docs/reference/j3system-sales-warehouse-query.md for full reference.
    """
    print(f"\nTraining on {schema_name} sales-warehouse schema...")

    vn.train(
        ddl="""
        CREATE TABLE InvVentas (
            VentaID INT PRIMARY KEY,
            NumeroDocumento NUMERIC,
            Fecha DATE,
            TercerosID INT,
            NroFactura NVARCHAR(50),
            DocumentosID INT,
            VendedorID INT
        );
        CREATE TABLE InvVentasDetalle (
            VentaDetalleID INT PRIMARY KEY,
            VentaID INT,
            AlmacenID INT,
            Cantidad DECIMAL,
            VentaSinIva MONEY,
            VentaMasIva MONEY
        );
        CREATE TABLE AdmAlmacen (
            AlmacenID INT PRIMARY KEY,
            AlmacenCodigo NVARCHAR(5),
            AlmacenNombre NVARCHAR(200)
        );
        """
    )

    warehouse_list = ", ".join(f"`{code}`" for code in WAREHOUSE_CODES)
    vn.train(
        documentation=f"""
        J3System ERP — Sales to Warehouse (separate from SmartBusiness banco_datos)

        CRITICAL RELATIONSHIP:
        - InvVentas.VentaID (int) ↔ InvVentasDetalle.VentaID (int) — 1:N line items.
        - Warehouse per line: InvVentasDetalle.AlmacenID → AdmAlmacen.AlmacenID.
        - Warehouse code: AdmAlmacen.AlmacenCodigo (alias Almancen in SELECT for readability).
        - InvImpresionFactura has Almancen but only recent e-invoice rows; prefer InvVentasDetalle.

        WAREHOUSE CODES ({len(WAREHOUSE_CODES)} active):
        {warehouse_list}

        CAVEATS:
        - One VentaID → multiple InvVentasDetalle rows; use CROSS APPLY for one warehouse per sale.
        - Filter warehouses with a.AlmacenCodigo IS NOT NULL AND a.AlmacenCodigo <> ''.
        - AdmAlmacenUbicacion exists for physical location beyond warehouse code.

        AMBIGUITY:
        - SmartBusiness branch "ALMACEN PRINCIPAL" uses DocumentosCodigo = 'FED' in banco_datos.
        - J3System warehouse questions use InvVentas + InvVentasDetalle + AdmAlmacen, NOT banco_datos.
        - If user asks "almacén por venta" or "bodega de la factura" in ERP context, query J3System.

        QUERY PATTERNS:
        - Line detail: JOIN InvVentas v + InvVentasDetalle d + LEFT JOIN AdmAlmacen a ON a.AlmacenID = d.AlmacenID
        - Per warehouse totals: GROUP BY a.AlmacenCodigo, a.AlmacenNombre
        - One warehouse per sale: CROSS APPLY TOP 1 d.AlmacenID per VentaID
        """
    )

    print("✓ J3System schema training complete!")


def get_j3system_training_examples() -> List[Tuple[str, str]]:
    """NL→SQL examples for J3System sales-to-warehouse queries."""
    return [
        (
            "Listar ventas con su almacén en J3System",
            build_sales_warehouse_detail_sql(top_n=20),
        ),
        (
            "Ventas agrupadas por bodega en J3System",
            build_sales_by_warehouse_sql(),
        ),
        (
            "Un almacén por venta en J3System sin duplicar líneas",
            build_one_warehouse_per_sale_sql(),
        ),
        (
            "Ventas del almacén FLO en J3System",
            build_sales_warehouse_detail_sql(warehouse_code="FLO", top_n=50),
        ),
        (
            "¿De qué bodega salió cada factura en J3System?",
            build_sales_warehouse_detail_sql(top_n=30),
        ),
        (
            "Códigos de almacén Almancen por venta con nombre",
            build_sales_warehouse_detail_sql(top_n=25),
        ),
        (
            "Tasa de conversión de cotizaciones a factura por vendedor en J3System",
            build_cotizacion_funnel_by_vendor_sql("2024-12-01", "2024-12-31"),
        ),
        (
            "SKUs con inventario crítico y alta rotación en J3System",
            build_critical_inventory_sql("2024-12-31", top_n=25),
        ),
        (
            "OTIF de entregas por bodega en J3System",
            build_otif_by_warehouse_sql("2024-12-01", "2024-12-31"),
        ),
        (
            "Conciliación de devoluciones ERP vs banco_datos por categoría",
            build_devoluciones_by_category_sql("2024-12-01", "2024-12-31"),
        ),
        (
            "Tasa de aceptación de factura electrónica DIAN por tipo de documento",
            build_factura_electronica_by_documento_sql("2024-12-01", "2024-12-31"),
        ),
        (
            "PyG contable por clase PUC (ingresos, gastos, costos) en J3System",
            build_contabilidad_pyg_clase_sql("2024-12-01", "2024-12-31"),
        ),
    ]


def train_with_examples(vn, examples: Optional[List[Tuple[str, str]]] = None):
    """
    Train Vanna with example question-SQL pairs.

    Args:
        vn: Vanna instance to train
        examples: List of (question, sql) tuples. Uses default examples if None.
    """
    if examples is None:
        examples = get_phase1_training_examples()

    print(f"\nTraining with {len(examples)} examples...")

    for question, sql in examples:
        try:
            vn.train(question=question, sql=sql)
        except Exception as e:
            print(f"⚠️ Skipped example '{question[:30]}...': {e}")

    print("✓ Example training complete!")


def get_phase1_training_examples() -> List[Tuple[str, str]]:
    """
    Phase 1: Core Business Patterns (25 examples)
    Based on real data from 1.4M records in SmartBusiness database.
    """
    return [
        # ============================================================
        # CATEGORY 1: TOP PERFORMERS (8 examples)
        # ============================================================
        # Top Products by Revenue
        (
            "Top 10 productos más vendidos por facturación este año",
            """
            SELECT TOP 10
                ArticulosNombre AS Producto,
                SUM(Cantidad) AS Unidades_Vendidas,
                SUM(TotalMasIva) AS Facturacion_Total,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Neta
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY ArticulosNombre
            ORDER BY Facturacion_Total DESC
            """,
        ),
        # Top Products by Quantity (Real data: AMARRES PARA TEJA leads)
        (
            "Productos más vendidos por cantidad",
            """
            SELECT TOP 10
                ArticulosNombre AS Producto,
                SUM(Cantidad) AS Cantidad_Total,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            GROUP BY ArticulosNombre
            ORDER BY Cantidad_Total DESC
            """,
        ),
        # Top Customers by Revenue (Real: FERRETERIA MAGRETH #1)
        (
            "Top 10 clientes con mayor facturación",
            """
            SELECT TOP 10
                REPLACE(REPLACE(LTRIM(RTRIM(TercerosNombres)), '  ', ' '), '  ', ' ') AS Cliente,
                SUM(TotalMasIva) AS Facturacion_Total,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Neta,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Compras,
                AVG((TotalSinIva - ValorCosto) * 100.0 / NULLIF(TotalSinIva, 0)) AS Margen_Promedio
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
              AND NULLIF(LTRIM(RTRIM(TercerosNombres)), '') IS NOT NULL
            GROUP BY REPLACE(REPLACE(LTRIM(RTRIM(TercerosNombres)), '  ', ' '), '  ', ' ')
            ORDER BY Facturacion_Total DESC
            """,
        ),
        # Top Vendors by Transactions (Real: CARLOS EFREY PASCUAS #1 with 102K txns)
        (
            "Top vendedores por número de transacciones",
            """
            SELECT TOP 10
                COALESCE(VendedorFactura, vendedor_codigo, VendedorAsignado) AS Vendedor,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Total_Transacciones,
                SUM(TotalMasIva) AS Ventas_Totales,
                SUM(TotalMasIva) / NULLIF(COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)), 0) AS Ticket_Promedio
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND (VendedorFactura IS NOT NULL OR vendedor_codigo IS NOT NULL)
            GROUP BY VendedorFactura, vendedor_codigo, VendedorAsignado
            ORDER BY Total_Transacciones DESC
            """,
        ),
        # Top Categories by Revenue (Real: CEMENTO GRIS $45B)
        (
            "Categorías con mayor facturación",
            """
            SELECT TOP 10
                categoria AS Categoria,
                SUM(TotalMasIva) AS Facturacion_Total,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Neta,
                COUNT(*) AS Numero_Transacciones,
                AVG((TotalSinIva - ValorCosto) * 100.0 / NULLIF(TotalSinIva, 0)) AS Margen_Promedio
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND categoria IS NOT NULL
            GROUP BY categoria
            ORDER BY Facturacion_Total DESC
            """,
        ),
        # Top Providers/Brands (Real: CEMEX $47B, ACESCO $43B)
        (
            "Top proveedores por ventas",
            """
            SELECT TOP 10
                proveedor AS Proveedor,
                SUM(TotalMasIva) AS Ventas_Totales,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Total,
                COUNT(DISTINCT ArticulosNombre) AS Numero_Productos
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND proveedor IS NOT NULL AND proveedor NOT IN ('^_^', '.', 'D', 'F', '')
            GROUP BY proveedor
            ORDER BY Ventas_Totales DESC
            """,
        ),
        # Top Vendors by Revenue
        (
            "Vendedores con mayores ventas",
            """
            SELECT TOP 10
                COALESCE(VendedorFactura, 'Sin Nombre') AS Vendedor,
                SUM(TotalMasIva) AS Ventas_Totales,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Ventas,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Generada
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND (VendedorFactura IS NOT NULL OR vendedor_codigo IS NOT NULL)
            GROUP BY VendedorFactura
            ORDER BY Ventas_Totales DESC
            """,
        ),
        # Top Cities (Geographic)
        (
            "Ciudades con mayor facturación",
            """
            SELECT TOP 10
                ciudad AS Ciudad,
                SUM(TotalMasIva) AS Facturacion_Total,
                COUNT(DISTINCT TercerosNombres) AS Numero_Clientes
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND ciudad IS NOT NULL
            GROUP BY ciudad
            ORDER BY Facturacion_Total DESC
            """,
        ),
        # ============================================================
        # CATEGORY 2: TIME-SERIES ANALYSIS (8 examples)
        # ============================================================
        # Monthly Sales Current Year
        (
            "Ventas mensuales del año actual",
            """
            SELECT
                MONTH(Fecha) AS Mes,
                DATENAME(MONTH, Fecha) AS Nombre_Mes,
                SUM(TotalMasIva) AS Ventas_Total,
                SUM(TotalSinIva - ValorCosto) AS Ganancia,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY MONTH(Fecha), DATENAME(MONTH, Fecha)
            ORDER BY Mes
            """,
        ),
        # Year-over-Year Comparison
        (
            "Comparación de ventas año contra año",
            """
            SELECT
                YEAR(Fecha) AS Año,
                SUM(TotalMasIva) AS Ventas_Total,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Total,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) >= YEAR(GETDATE()) - 2
            GROUP BY YEAR(Fecha)
            ORDER BY Año DESC
            """,
        ),
        # Last 30 Days Trend
        (
            "Ventas de los últimos 30 días",
            """
            SELECT
                Fecha,
                SUM(TotalMasIva) AS Ventas_Diarias,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND Fecha >= DATEADD(DAY, -30, GETDATE())
            GROUP BY Fecha
            ORDER BY Fecha DESC
            """,
        ),
        # Quarterly Analysis
        (
            "Ventas por trimestre",
            """
            SELECT
                YEAR(Fecha) AS Año,
                DATEPART(QUARTER, Fecha) AS Trimestre,
                SUM(TotalMasIva) AS Ventas_Total,
                SUM(TotalSinIva - ValorCosto) AS Ganancia,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) >= YEAR(GETDATE()) - 1
            GROUP BY YEAR(Fecha), DATEPART(QUARTER, Fecha)
            ORDER BY Año DESC, Trimestre DESC
            """,
        ),
        # Daily Average by Month
        (
            "Promedio de ventas diarias por mes",
            """
            SELECT
                YEAR(Fecha) AS Año,
                MONTH(Fecha) AS Mes,
                DATENAME(MONTH, Fecha) AS Nombre_Mes,
                AVG(Ventas_Diarias) AS Promedio_Ventas_Diarias,
                AVG(Num_Transacciones) AS Promedio_Transacciones_Diarias
            FROM (
                SELECT
                    Fecha,
                    SUM(TotalMasIva) AS Ventas_Diarias,
                    COUNT(*) AS Num_Transacciones
                FROM banco_datos
                WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
                GROUP BY Fecha
            ) AS Ventas_Diarias
            GROUP BY YEAR(Fecha), MONTH(Fecha), DATENAME(MONTH, Fecha)
            ORDER BY Año DESC, Mes DESC
            """,
        ),
        # Year-Month Detail
        (
            "Ventas por mes comparando años",
            """
            SELECT
                MONTH(Fecha) AS Mes,
                SUM(CASE WHEN YEAR(Fecha) = YEAR(GETDATE()) THEN TotalMasIva ELSE 0 END) AS Ventas_Año_Actual,
                SUM(CASE WHEN YEAR(Fecha) = YEAR(GETDATE()) - 1 THEN TotalMasIva ELSE 0 END) AS Ventas_Año_Anterior,
                SUM(CASE WHEN YEAR(Fecha) = YEAR(GETDATE()) THEN TotalSinIva - ValorCosto ELSE 0 END) AS Ganancia_Actual
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) >= YEAR(GETDATE()) - 1
            GROUP BY MONTH(Fecha)
            ORDER BY Mes
            """,
        ),
        # Weekday Sales Volume (Spanish labels)
        (
            "Días de la semana con mayor volumen de ventas",
            """
            SELECT
                CASE DATENAME(WEEKDAY, Fecha)
                    WHEN 'Monday' THEN 'Lunes'
                    WHEN 'Tuesday' THEN 'Martes'
                    WHEN 'Wednesday' THEN 'Miércoles'
                    WHEN 'Thursday' THEN 'Jueves'
                    WHEN 'Friday' THEN 'Viernes'
                    WHEN 'Saturday' THEN 'Sábado'
                    WHEN 'Sunday' THEN 'Domingo'
                    ELSE DATENAME(WEEKDAY, Fecha)
                END AS Dia_Semana,
                SUM(Cantidad) AS Volumen_Vendido,
                SUM(TotalMasIva) AS Ventas_Totales,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            GROUP BY DATENAME(WEEKDAY, Fecha)
            ORDER BY Volumen_Vendido DESC
            """,
        ),
        # Weekday Sales Distribution (chronological order)
        (
            "Ventas por día de la semana en orden",
            """
            WITH ventas_por_dia AS (
                SELECT
                    ((DATEPART(WEEKDAY, Fecha) + @@DATEFIRST + 5) % 7) + 1 AS Dia_Orden,
                    TotalMasIva,
                    TotalSinIva,
                    ValorCosto
                FROM banco_datos
                WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
                AND Fecha >= DATEADD(MONTH, -3, GETDATE())
            )
            SELECT
                CASE Dia_Orden
                    WHEN 1 THEN 'Lunes'
                    WHEN 2 THEN 'Martes'
                    WHEN 3 THEN 'Miércoles'
                    WHEN 4 THEN 'Jueves'
                    WHEN 5 THEN 'Viernes'
                    WHEN 6 THEN 'Sábado'
                    WHEN 7 THEN 'Domingo'
                END AS Dia_Semana,
                Dia_Orden,
                SUM(TotalMasIva) AS Ventas_Totales,
                SUM(TotalSinIva - ValorCosto) AS Ganancia,
                COUNT(*) AS Numero_Transacciones
            FROM ventas_por_dia
            GROUP BY Dia_Orden
            ORDER BY Dia_Orden
            """,
        ),
        # ============================================================
        # CATEGORY 3: CATEGORY & BRAND ANALYSIS (6 examples)
        # ============================================================
        # Branch / Store Sales (SIKA CENTER is FEF, not a customer)
        (
            "Ventas del Sika Center este año",
            """
            SELECT
                MONTH(Fecha) AS Mes,
                DATENAME(MONTH, Fecha) AS Nombre_Mes,
                SUM(TotalMasIva) AS Ventas_Totales,
                SUM(TotalSinIva - ValorCosto) AS Ganancia,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo = 'FEF'
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY MONTH(Fecha), DATENAME(MONTH, Fecha)
            ORDER BY Mes
            """,
        ),
        (
            "Ventas de la sede Sika Center por mes",
            """
            SELECT
                YEAR(Fecha) AS Año,
                MONTH(Fecha) AS Mes,
                DATENAME(MONTH, Fecha) AS Nombre_Mes,
                SUM(TotalMasIva) AS Ventas_Totales,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo = 'FEF'
            GROUP BY YEAR(Fecha), MONTH(Fecha), DATENAME(MONTH, Fecha)
            ORDER BY Año DESC, Mes DESC
            """,
        ),
        (
            "dame una lista de los productos menos vendidos en el sika center",
            """
            SELECT TOP 10
                ArticulosNombre AS Producto,
                SUM(TotalMasIva) AS Ventas,
                SUM(Cantidad) AS Cantidad_Vendida,
                SUM(TotalSinIva - ValorCosto) AS Ganancia
            FROM banco_datos
            WHERE DocumentosCodigo = 'FEF'
            GROUP BY ArticulosNombre
            ORDER BY Ventas ASC
            """,
        ),
        (
            "ventas de sika por documento",
            """
            SELECT
                bd.DocumentosCodigo AS Codigo_Sede,
                CASE
                    WHEN bd.DocumentosCodigo = 'FED' THEN 'Factura Almacén'
                    WHEN bd.DocumentosCodigo = 'FEF' THEN 'Factura Florencia (Sika Center)'
                    WHEN bd.DocumentosCodigo = 'FET' THEN 'Factura Calle 5'
                    ELSE bd.DocumentosCodigo
                END AS Sede,
                COUNT(*) AS Numero_Transacciones,
                SUM(bd.TotalMasIva) AS Ventas_Totales,
                SUM(bd.TotalSinIva - bd.ValorCosto) AS Ganancia
            FROM banco_datos bd
            LEFT JOIN productos_adicional pa
                ON bd.ArticulosCodigo COLLATE DATABASE_DEFAULT
                 = pa.producto_codigo COLLATE DATABASE_DEFAULT
            WHERE bd.DocumentosCodigo IN ('FED', 'FEF', 'FET')
              AND (
                UPPER(LTRIM(RTRIM(COALESCE(bd.proveedor COLLATE DATABASE_DEFAULT, pa.proveedor_descripcion COLLATE DATABASE_DEFAULT, '')))) LIKE '%SIKA%'
                OR UPPER(LTRIM(RTRIM(COALESCE(bd.marca COLLATE DATABASE_DEFAULT, pa.producto_marca COLLATE DATABASE_DEFAULT, '')))) LIKE '%SIKA%'
                OR UPPER(bd.ArticulosNombre COLLATE DATABASE_DEFAULT) LIKE '%SIKA%'
              )
            GROUP BY bd.DocumentosCodigo
            ORDER BY Ventas_Totales DESC
            """,
        ),
        (
            "ventas de sika por almacen",
            """
            SELECT
                bd.AlmacenCodigo AS Codigo_Almacen,
                COALESCE(a.AlmacenNombre, bd.AlmacenCodigo) AS Nombre_Almacen,
                COUNT(*) AS Numero_Transacciones,
                SUM(bd.TotalMasIva) AS Ventas_Totales,
                SUM(bd.TotalSinIva - bd.ValorCosto) AS Ganancia
            FROM banco_datos bd
            LEFT JOIN productos_adicional pa
                ON bd.ArticulosCodigo COLLATE DATABASE_DEFAULT
                 = pa.producto_codigo COLLATE DATABASE_DEFAULT
            LEFT JOIN J3System.dbo.AdmAlmacen a
                ON a.AlmacenCodigo COLLATE DATABASE_DEFAULT
                 = bd.AlmacenCodigo COLLATE DATABASE_DEFAULT
            WHERE bd.DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
              AND bd.AlmacenCodigo IS NOT NULL AND LTRIM(RTRIM(bd.AlmacenCodigo)) <> ''
              AND (
                UPPER(LTRIM(RTRIM(COALESCE(bd.proveedor COLLATE DATABASE_DEFAULT, pa.proveedor_descripcion COLLATE DATABASE_DEFAULT, '')))) LIKE '%SIKA%'
                OR UPPER(LTRIM(RTRIM(COALESCE(bd.marca COLLATE DATABASE_DEFAULT, pa.producto_marca COLLATE DATABASE_DEFAULT, '')))) LIKE '%SIKA%'
                OR UPPER(bd.ArticulosNombre COLLATE DATABASE_DEFAULT) LIKE '%SIKA%'
              )
            GROUP BY bd.AlmacenCodigo, a.AlmacenNombre
            ORDER BY Ventas_Totales DESC
            """,
        ),
        (
            "ventas de sika en flo",
            """
            SELECT
                bd.AlmacenCodigo AS Codigo_Almacen,
                CASE
                    WHEN bd.AlmacenCodigo = 'FLO' THEN 'ALMACEN FLORENCIA (Sika Center)'
                    ELSE COALESCE(a.AlmacenNombre, bd.AlmacenCodigo)
                END AS Nombre_Almacen,
                COUNT(*) AS Numero_Transacciones,
                SUM(bd.TotalMasIva) AS Ventas_Totales,
                SUM(bd.TotalSinIva - bd.ValorCosto) AS Ganancia
            FROM banco_datos bd
            LEFT JOIN productos_adicional pa
                ON bd.ArticulosCodigo COLLATE DATABASE_DEFAULT
                 = pa.producto_codigo COLLATE DATABASE_DEFAULT
            LEFT JOIN J3System.dbo.AdmAlmacen a
                ON a.AlmacenCodigo COLLATE DATABASE_DEFAULT
                 = bd.AlmacenCodigo COLLATE DATABASE_DEFAULT
            WHERE bd.DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
              AND bd.AlmacenCodigo = 'FLO'
              AND (
                UPPER(LTRIM(RTRIM(COALESCE(bd.proveedor COLLATE DATABASE_DEFAULT, pa.proveedor_descripcion COLLATE DATABASE_DEFAULT, '')))) LIKE '%SIKA%'
                OR UPPER(LTRIM(RTRIM(COALESCE(bd.marca COLLATE DATABASE_DEFAULT, pa.producto_marca COLLATE DATABASE_DEFAULT, '')))) LIKE '%SIKA%'
                OR UPPER(bd.ArticulosNombre COLLATE DATABASE_DEFAULT) LIKE '%SIKA%'
              )
            GROUP BY bd.AlmacenCodigo, a.AlmacenNombre
            """,
        ),
        (
            "Ventas de Calle 5 este año",
            """
            SELECT
                MONTH(Fecha) AS Mes,
                DATENAME(MONTH, Fecha) AS Nombre_Mes,
                SUM(TotalMasIva) AS Ventas_Totales,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo = 'FET'
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY MONTH(Fecha), DATENAME(MONTH, Fecha)
            ORDER BY Mes
            """,
        ),
        # Subcategory Breakdown for Top Category
        (
            "Subcategorías dentro de CEMENTO GRIS",
            """
            SELECT
                subcategoria AS Subcategoria,
                SUM(TotalMasIva) AS Facturacion,
                SUM(Cantidad) AS Volumen_KG,
                COUNT(*) AS Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND categoria = 'CEMENTO GRIS'
            AND subcategoria IS NOT NULL
            GROUP BY subcategoria
            ORDER BY Facturacion DESC
            """,
        ),
        # SIKA Products Analysis (Real: $27B provider)
        (
            "Productos de SIKA más vendidos",
            """
            SELECT TOP 10
                ArticulosNombre AS Producto,
                SUM(TotalMasIva) AS Ventas,
                SUM(Cantidad) AS Cantidad_Vendida,
                AVG(TotalMasIva / NULLIF(Cantidad, 0)) AS Precio_Promedio
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND (
                UPPER(LTRIM(RTRIM(COALESCE(proveedor, '')))) LIKE '%SIKA%'
                OR UPPER(LTRIM(RTRIM(COALESCE(marca, '')))) LIKE '%SIKA%'
                OR UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) LIKE '%SIKA%'
                OR UPPER(LTRIM(RTRIM(COALESCE(subcategoria, '')))) LIKE '%SIKA%'
                OR UPPER(LTRIM(RTRIM(COALESCE(ArticulosNombre, '')))) LIKE '%SIKA%'
            )
            GROUP BY ArticulosNombre
            ORDER BY Ventas DESC
            """,
        ),
        # CEMEX vs ACESCO Comparison
        (
            "Comparación de ventas entre CEMEX y ACESCO",
            """
            SELECT
                CASE
                    WHEN proveedor = 'CEMEX' THEN 'CEMEX'
                    WHEN proveedor = 'ACESCO' THEN 'ACESCO'
                END AS Proveedor,
                SUM(TotalMasIva) AS Ventas_Totales,
                SUM(TotalSinIva - ValorCosto) AS Ganancia,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Ventas,
                SUM(TotalMasIva) / NULLIF(COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)), 0) AS Ticket_Promedio
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND proveedor IN ('CEMEX', 'ACESCO')
            GROUP BY proveedor
            ORDER BY Ventas_Totales DESC
            """,
        ),
        # Category Market Share
        (
            "Participación de mercado por categoría",
            """
            SELECT
                categoria,
                SUM(TotalMasIva) AS Ventas_Categoria,
                SUM(TotalMasIva) * 100.0 / SUM(SUM(TotalMasIva)) OVER () AS Porcentaje_Mercado,
                SUM(TotalSinIva - ValorCosto) AS Ganancia
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND categoria IS NOT NULL
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY categoria
            ORDER BY Ventas_Categoria DESC
            """,
        ),
        # Products in Specific Category
        (
            "Productos más vendidos de HIERRO",
            """
            SELECT TOP 10
                ArticulosNombre AS Producto,
                SUM(TotalMasIva) AS Ventas,
                SUM(Cantidad) AS Cantidad_KG,
                SUM(TotalSinIva - ValorCosto) AS Ganancia,
                COUNT(*) AS Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) = 'HIERRO'
            GROUP BY ArticulosNombre
            ORDER BY Ventas DESC
            """,
        ),
        # Multi-brand Search
        (
            "Ventas de productos PAVCO o EUROCERAMICA",
            """
            SELECT
                Marca_Proveedor,
                SUM(TotalMasIva) AS Ventas_Totales,
                COUNT(*) AS Numero_Transacciones,
                SUM(TotalSinIva - ValorCosto) AS Ganancia
            FROM (
                SELECT
                    bd.TotalMasIva,
                    bd.TotalSinIva,
                    bd.ValorCosto,
                    CASE
                        WHEN UPPER(LTRIM(RTRIM(COALESCE(
                            bd.proveedor COLLATE DATABASE_DEFAULT,
                            pa.proveedor_descripcion COLLATE DATABASE_DEFAULT, ''))))
                             IN ('PAVCO', 'EUROCERAMICA')
                            THEN UPPER(LTRIM(RTRIM(COALESCE(
                            bd.proveedor COLLATE DATABASE_DEFAULT,
                            pa.proveedor_descripcion COLLATE DATABASE_DEFAULT, ''))))
                        WHEN UPPER(LTRIM(RTRIM(COALESCE(
                            bd.marca COLLATE DATABASE_DEFAULT,
                            pa.producto_marca COLLATE DATABASE_DEFAULT, ''))))
                             IN ('PAVCO', 'EUROCERAMICA')
                            THEN UPPER(LTRIM(RTRIM(COALESCE(
                            bd.marca COLLATE DATABASE_DEFAULT,
                            pa.producto_marca COLLATE DATABASE_DEFAULT, ''))))
                        WHEN UPPER(bd.ArticulosNombre COLLATE DATABASE_DEFAULT) LIKE '%PAVCO%' THEN 'PAVCO'
                        WHEN UPPER(bd.ArticulosNombre COLLATE DATABASE_DEFAULT) LIKE '%EUROCERAMICA%' THEN 'EUROCERAMICA'
                        ELSE NULL
                    END AS Marca_Proveedor
                FROM banco_datos bd
                LEFT JOIN productos_adicional pa
                    ON bd.ArticulosCodigo COLLATE DATABASE_DEFAULT
                     = pa.producto_codigo COLLATE DATABASE_DEFAULT
                WHERE bd.DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            ) AS ventas_marca
            WHERE Marca_Proveedor IS NOT NULL
            GROUP BY Marca_Proveedor
            ORDER BY Ventas_Totales DESC
            """,
        ),
        # ============================================================
        # CATEGORY 4: PROFIT & MARGIN ANALYSIS (3 examples - Bonus for Phase 1)
        # ============================================================
        # Margin by Category
        (
            "Margen de ganancia por categoría",
            """
            SELECT TOP 10
                categoria,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Total,
                SUM(TotalSinIva) AS Ventas_Netas,
                AVG((TotalSinIva - ValorCosto) * 100.0 / NULLIF(TotalSinIva, 0)) AS Margen_Promedio_Pct,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND TotalSinIva > 0
            AND categoria IS NOT NULL
            GROUP BY categoria
            ORDER BY Margen_Promedio_Pct DESC
            """,
        ),
        # Low Margin Products
        (
            "Productos con margen menor al 10%",
            """
            SELECT TOP 10
                ArticulosNombre AS Producto,
                AVG((TotalSinIva - ValorCosto) * 100.0 / NULLIF(TotalSinIva, 0)) AS Margen_Promedio,
                SUM(TotalMasIva) AS Ventas_Totales,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Total
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND TotalSinIva > 0
            GROUP BY ArticulosNombre
            HAVING AVG((TotalSinIva - ValorCosto) * 100.0 / NULLIF(TotalSinIva, 0)) < 10
            ORDER BY Ventas_Totales DESC
            """,
        ),
        # Customer Profitability
        (
            "Clientes más rentables por ganancia",
            """
            SELECT TOP 10
                TercerosNombres AS Cliente,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Total,
                SUM(TotalMasIva) AS Facturacion,
                AVG((TotalSinIva - ValorCosto) * 100.0 / NULLIF(TotalSinIva, 0)) AS Margen_Promedio,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Compras
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND TotalSinIva > 0
            GROUP BY TercerosNombres
            ORDER BY Ganancia_Total DESC
            """,
        ),
        # ============================================================
        # CATEGORY 5: VENDOR PERFORMANCE (2 examples - Bonus for Phase 1)
        # ============================================================
        # Vendor Transaction vs Value Analysis
        (
            "Análisis de volumen vs valor por vendedor",
            """
            SELECT TOP 10
                COALESCE(VendedorFactura, vendedor_codigo) AS Vendedor,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Ventas,
                SUM(TotalMasIva) AS Ventas_Totales,
                SUM(TotalMasIva) / NULLIF(COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)), 0) AS Ticket_Promedio,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Generada
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND (VendedorFactura IS NOT NULL OR vendedor_codigo IS NOT NULL)
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY VendedorFactura, vendedor_codigo
            ORDER BY Numero_Ventas DESC
            """,
        ),
        # Vendor Commission Pattern
        (
            "Vendedores con mejor desempeño este mes",
            """
            SELECT TOP 10
                COALESCE(
                    NULLIF(LTRIM(RTRIM(VendedorFactura)), ''),
                    'Código: ' + vendedor_codigo,
                    VendedorAsignado
                ) AS Vendedor,
                COUNT(*) AS Ventas_Este_Mes,
                SUM(TotalMasIva) AS Total_Vendido,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Generada
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            AND MONTH(Fecha) = MONTH(GETDATE())
            AND (VendedorFactura IS NOT NULL OR vendedor_codigo IS NOT NULL
                 OR VendedorAsignado IS NOT NULL)
            GROUP BY COALESCE(
                NULLIF(LTRIM(RTRIM(VendedorFactura)), ''),
                'Código: ' + vendedor_codigo,
                VendedorAsignado
            )
            ORDER BY Total_Vendido DESC
            """,
        ),
        # ============================================================
        # PHASE 1 EXTENDED: ADDITIONAL EXAMPLES FROM REAL DATA (20 examples)
        # Generated from database_explained.json real business data
        # ============================================================
        # Real Brand: CEMEX
        (
            "Ventas de productos CEMEX en 2025",
            """
            SELECT
                ArticulosNombre AS Producto,
                SUM(TotalMasIva) AS Ventas_Total,
                SUM(Cantidad) AS Cantidad_Vendida,
                SUM(TotalSinIva - ValorCosto) AS Ganancia
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            AND (
                UPPER(LTRIM(RTRIM(COALESCE(proveedor, '')))) LIKE '%CEMEX%'
                OR UPPER(LTRIM(RTRIM(COALESCE(marca, '')))) LIKE '%CEMEX%'
                OR UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) LIKE '%CEMEX%'
                OR UPPER(LTRIM(RTRIM(COALESCE(subcategoria, '')))) LIKE '%CEMEX%'
                OR UPPER(LTRIM(RTRIM(COALESCE(ArticulosNombre, '')))) LIKE '%CEMEX%'
            )
            GROUP BY ArticulosNombre
            ORDER BY Ventas_Total DESC
            """,
        ),
        # Brand Profitability (normalized proveedor/marca)
        (
            "Las marcas más rentables por ganancia total",
            """
            SELECT TOP 10
                Marca,
                SUM(TotalSinIva - ValorCosto) AS Ganancia,
                SUM(TotalMasIva) AS Ventas,
                COUNT(*) AS Transacciones
            FROM (
                SELECT
                    UPPER(LTRIM(RTRIM(COALESCE(NULLIF(proveedor, ''), NULLIF(marca, ''))))) AS Marca,
                    TotalSinIva,
                    ValorCosto,
                    TotalMasIva
                FROM banco_datos
                WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
                AND (NULLIF(LTRIM(RTRIM(proveedor)), '') IS NOT NULL OR NULLIF(LTRIM(RTRIM(marca)), '') IS NOT NULL)
            ) AS marcas_norm
            WHERE Marca NOT LIKE '%MATERIALES%'
            AND Marca NOT LIKE '%SERVICIO%'
            AND Marca NOT LIKE '%HERRAMIENAS%'
            AND Marca NOT LIKE '%REVESTIMIENTO%'
            AND Marca NOT LIKE '%PRODUCTOS EXCLUIDOS%'
            GROUP BY Marca
            ORDER BY Ganancia DESC
            """,
        ),
        # Real Brand: ACESCO
        (
            "Productos ACESCO más vendidos este año",
            """
            SELECT TOP 10
                ArticulosNombre AS Producto,
                SUM(TotalMasIva) AS Ventas,
                SUM(Cantidad) AS Unidades,
                AVG(TotalMasIva / NULLIF(Cantidad, 0)) AS Precio_Promedio
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            AND (
                UPPER(LTRIM(RTRIM(COALESCE(proveedor, '')))) LIKE '%ACESCO%'
                OR UPPER(LTRIM(RTRIM(COALESCE(marca, '')))) LIKE '%ACESCO%'
                OR UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) LIKE '%ACESCO%'
                OR UPPER(LTRIM(RTRIM(COALESCE(subcategoria, '')))) LIKE '%ACESCO%'
                OR UPPER(LTRIM(RTRIM(COALESCE(ArticulosNombre, '')))) LIKE '%ACESCO%'
            )
            GROUP BY ArticulosNombre
            ORDER BY Ventas DESC
            """,
        ),
        # Real Brand: PAVCO
        (
            "Ventas totales de PAVCO por mes",
            """
            SELECT
                MONTH(Fecha) AS Mes,
                DATENAME(MONTH, Fecha) AS Nombre_Mes,
                SUM(TotalMasIva) AS Ventas,
                SUM(TotalSinIva - ValorCosto) AS Ganancia,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Ventas
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            AND (
                UPPER(LTRIM(RTRIM(COALESCE(proveedor, '')))) LIKE '%PAVCO%'
                OR UPPER(LTRIM(RTRIM(COALESCE(marca, '')))) LIKE '%PAVCO%'
                OR UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) LIKE '%PAVCO%'
                OR UPPER(LTRIM(RTRIM(COALESCE(subcategoria, '')))) LIKE '%PAVCO%'
                OR UPPER(LTRIM(RTRIM(COALESCE(ArticulosNombre, '')))) LIKE '%PAVCO%'
            )
            GROUP BY MONTH(Fecha), DATENAME(MONTH, Fecha)
            ORDER BY Mes
            """,
        ),
        # Real Brand: EUROCERAMICA
        (
            "Productos EUROCERAMICA en inventario vendido",
            """
            SELECT TOP 15
                bd.ArticulosNombre AS Producto,
                SUM(bd.TotalMasIva) AS Ventas_Total,
                SUM(bd.Cantidad) AS Unidades_Vendidas,
                AVG((bd.TotalSinIva - bd.ValorCosto) * 100.0 / NULLIF(bd.TotalSinIva, 0)) AS Margen_Promedio
            FROM banco_datos bd
            LEFT JOIN productos_adicional pa
                ON bd.ArticulosCodigo COLLATE DATABASE_DEFAULT
                 = pa.producto_codigo COLLATE DATABASE_DEFAULT
            WHERE bd.DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND (
                UPPER(LTRIM(RTRIM(COALESCE(
                    bd.proveedor COLLATE DATABASE_DEFAULT,
                    pa.proveedor_descripcion COLLATE DATABASE_DEFAULT, ''))))
                 IN ('EUROCERAMICA')
                OR UPPER(LTRIM(RTRIM(COALESCE(
                    bd.marca COLLATE DATABASE_DEFAULT,
                    pa.producto_marca COLLATE DATABASE_DEFAULT, ''))))
                 IN ('EUROCERAMICA')
                OR UPPER(bd.ArticulosNombre COLLATE DATABASE_DEFAULT) LIKE '%EUROCERAMICA%'
            )
            GROUP BY bd.ArticulosNombre
            ORDER BY Ventas_Total DESC
            """,
        ),
        # Real Vendor: CARLOS EFREY PASCUAS
        (
            "Ventas del vendedor CARLOS EFREY PASCUAS",
            """
            SELECT
                ArticulosNombre AS Producto,
                SUM(TotalMasIva) AS Ventas,
                SUM(Cantidad) AS Unidades,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Generada
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            AND (
                UPPER(LTRIM(RTRIM(COALESCE(VendedorFactura, '')))) LIKE '%CARLOS%EFREY%'
                OR UPPER(LTRIM(RTRIM(COALESCE(VendedorFactura, '')))) LIKE '%PASCUAS%'
            )
            GROUP BY ArticulosNombre
            ORDER BY Ventas DESC
            """,
        ),
        # Real Vendor: YULI ALEJANDRA HIGUERA
        (
            "Productos vendidos por YULI ALEJANDRA HIGUERA",
            """
            SELECT TOP 10
                ArticulosNombre AS Producto,
                SUM(TotalMasIva) AS Ventas,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Ventas,
                SUM(TotalMasIva) / NULLIF(COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)), 0) AS Ticket_Promedio
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            AND (VendedorFactura LIKE '%YULI%' OR VendedorFactura LIKE '%HIGUERA%')
            GROUP BY ArticulosNombre
            ORDER BY Ventas DESC
            """,
        ),
        # Real Customer: FERRETERIA MAGRETH
        (
            "Compras de FERRETERIA MAGRETH S A S",
            """
            SELECT
                ArticulosNombre AS Producto,
                SUM(TotalMasIva) AS Total_Comprado,
                SUM(Cantidad) AS Cantidad,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Compras
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            AND UPPER(LTRIM(RTRIM(COALESCE(TercerosNombres, '')))) LIKE '%FERRETERIA%MAGRETH%'
            GROUP BY ArticulosNombre
            ORDER BY Total_Comprado DESC
            """,
        ),
        # Real Customer: FREDI TRUJILLO
        (
            "Historial de compras de FREDI TRUJILLO CULMA",
            """
            SELECT
                MONTH(Fecha) AS Mes,
                SUM(TotalMasIva) AS Facturacion_Mensual,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Compras,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Generada
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            AND UPPER(LTRIM(RTRIM(COALESCE(TercerosNombres, '')))) LIKE '%FREDI%TRUJILLO%'
            GROUP BY MONTH(Fecha)
            ORDER BY Mes
            """,
        ),
        # Real Product: AMARRES PARA TEJA
        (
            "Historial de ventas de AMARRES PARA TEJA",
            """
            SELECT
                YEAR(Fecha) AS Año,
                MONTH(Fecha) AS Mes,
                SUM(Cantidad) AS Unidades_Vendidas,
                SUM(TotalMasIva) AS Ventas,
                AVG(TotalMasIva / NULLIF(Cantidad, 0)) AS Precio_Promedio
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND ArticulosNombre = 'AMARRES PARA TEJA'
            AND Fecha >= DATEADD(YEAR, -2, GETDATE())
            GROUP BY YEAR(Fecha), MONTH(Fecha)
            ORDER BY Año DESC, Mes DESC
            """,
        ),
        # Real Product: CEMENTO GRIS CEMEX
        (
            "Ventas mensuales de CEMENTO GRIS USO GENERAL CEMEX 50KG",
            """
            SELECT
                MONTH(Fecha) AS Mes,
                DATENAME(MONTH, Fecha) AS Nombre_Mes,
                SUM(Cantidad) AS Bolsas_Vendidas,
                SUM(TotalMasIva) AS Ventas,
                AVG(TotalMasIva / NULLIF(Cantidad, 0)) AS Precio_Promedio_Por_Bolsa
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND UPPER(LTRIM(RTRIM(COALESCE(ArticulosNombre, '')))) LIKE '%CEMENTO%GRIS%CEMEX%50KG%'
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY MONTH(Fecha), DATENAME(MONTH, Fecha)
            ORDER BY Mes
            """,
        ),
        # Real Category: CEMENTO GRIS
        (
            "Análisis de ventas de CEMENTO GRIS por proveedor",
            """
            SELECT
                proveedor AS Proveedor,
                SUM(TotalMasIva) AS Ventas,
                SUM(Cantidad) AS Cantidad_Total,
                COUNT(DISTINCT ArticulosNombre) AS Variedad_Productos
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) LIKE '%CEMENTO%GRIS%'
            AND YEAR(Fecha) = YEAR(GETDATE())
            AND NULLIF(LTRIM(RTRIM(COALESCE(proveedor, ''))), '') IS NOT NULL
            GROUP BY proveedor
            ORDER BY Ventas DESC
            """,
        ),
        # Real Category: HIERRO
        (
            "Top productos de HIERRO por rentabilidad",
            """
            SELECT TOP 15
                ArticulosNombre AS Producto,
                SUM(TotalSinIva - ValorCosto) AS Ganancia_Total,
                SUM(TotalMasIva) AS Ventas,
                AVG((TotalSinIva - ValorCosto) * 100.0 / NULLIF(TotalSinIva, 0)) AS Margen_Porcentaje
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) = 'HIERRO'
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY ArticulosNombre
            ORDER BY Ganancia_Total DESC
            """,
        ),
        # Real Category: ZINC
        (
            "Ventas de productos ZINC por mes",
            """
            SELECT
                YEAR(Fecha) AS Año,
                MONTH(Fecha) AS Mes,
                SUM(TotalMasIva) AS Ventas,
                SUM(Cantidad) AS Kilos_Vendidos,
                COUNT(DISTINCT TercerosNombres) AS Numero_Clientes
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) = 'ZINC'
            AND Fecha >= DATEADD(MONTH, -12, GETDATE())
            GROUP BY YEAR(Fecha), MONTH(Fecha)
            ORDER BY Año DESC, Mes DESC
            """,
        ),
        # Document Type Analysis
        (
            "Comparación de ventas por tipo de documento",
            SqlRoutingMixin._document_type_sales_sql_template(),
        ),
        # Credit Sales Analysis
        (
            "Ventas a crédito vs contado",
            """
            SELECT
                CASE
                    WHEN DiasCredito = 0 THEN 'Contado'
                    ELSE 'Credito'
                END AS Tipo_Venta,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Ventas,
                SUM(TotalMasIva) AS Ventas_Total,
                AVG(DiasCredito) AS Promedio_Dias_Credito,
                SUM(TotalSinIva - ValorCosto) AS Ganancia
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY CASE WHEN DiasCredito = 0 THEN 'Contado' ELSE 'Credito' END
            ORDER BY Ventas_Total DESC
            """,
        ),
        # Geographic Analysis
        (
            "Ventas por departamento en el Huila",
            """
            SELECT
                ciudad AS Ciudad,
                SUM(TotalMasIva) AS Ventas,
                COUNT(DISTINCT TercerosNombres) AS Numero_Clientes,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND departamento = 'HUILA'
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY ciudad
            ORDER BY Ventas DESC
            """,
        ),
        # Tax Analysis
        (
            "Análisis de IVA por tasa",
            """
            SELECT
                Iva AS Tasa_IVA,
                COUNT(*) AS Numero_Transacciones,
                SUM(TotalMasIva) AS Ventas_Con_IVA,
                SUM(TotalSinIva) AS Ventas_Sin_IVA,
                SUM(TotalMasIva - TotalSinIva) AS Total_IVA_Cobrado
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY Iva
            ORDER BY Tasa_IVA
            """,
        ),
        # Tax/IVA Analysis (uses available schema fields)
        (
            "Productos con mayor IVA aplicado",
            """
            SELECT TOP 10
                ArticulosNombre AS Producto,
                AVG(TotalMasIva - TotalSinIva) AS IVA_Promedio,
                SUM(TotalMasIva - TotalSinIva) AS IVA_Total,
                SUM(TotalMasIva) AS Ventas_Total,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Ventas
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY ArticulosNombre
            ORDER BY IVA_Total DESC
            """,
        ),
        # Combined Brand + Vendor Analysis
        (
            "Ventas de SIKA por vendedor CARLOS EFREY PASCUAS",
            """
            SELECT
                ArticulosNombre AS Producto,
                SUM(TotalMasIva) AS Ventas,
                SUM(Cantidad) AS Unidades,
                SUM(TotalSinIva - ValorCosto) AS Ganancia
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            AND (
                UPPER(LTRIM(RTRIM(COALESCE(proveedor, '')))) LIKE '%SIKA%'
                OR UPPER(LTRIM(RTRIM(COALESCE(marca, '')))) LIKE '%SIKA%'
                OR UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) LIKE '%SIKA%'
                OR UPPER(LTRIM(RTRIM(COALESCE(subcategoria, '')))) LIKE '%SIKA%'
                OR UPPER(LTRIM(RTRIM(COALESCE(ArticulosNombre, '')))) LIKE '%SIKA%'
            )
            AND (
                UPPER(LTRIM(RTRIM(COALESCE(VendedorFactura, '')))) LIKE '%CARLOS%EFREY%'
                OR UPPER(LTRIM(RTRIM(COALESCE(VendedorFactura, '')))) LIKE '%PASCUAS%'
            )
            GROUP BY ArticulosNombre
            ORDER BY Ventas DESC
            """,
        ),
        # Customer Segmentation
        (
            "Segmentación de clientes por volumen de compra",
            """
            SELECT
                CASE
                    WHEN Compra_Total >= 1000000000 THEN 'VIP (> $1B)'
                    WHEN Compra_Total >= 100000000 THEN 'Mayorista (> $100M)'
                    WHEN Compra_Total >= 10000000 THEN 'Regular (> $10M)'
                    ELSE 'Minorista (< $10M)'
                END AS Segmento,
                COUNT(*) AS Numero_Clientes,
                AVG(Compra_Total) AS Promedio_Compra,
                SUM(Compra_Total) AS Ventas_Segmento
            FROM (
                SELECT
                    TercerosNombres,
                    SUM(TotalMasIva) AS Compra_Total
                FROM banco_datos
                WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
                AND YEAR(Fecha) = YEAR(GETDATE())
                GROUP BY TercerosNombres
            ) AS Clientes
            GROUP BY CASE
                WHEN Compra_Total >= 1000000000 THEN 'VIP (> $1B)'
                WHEN Compra_Total >= 100000000 THEN 'Mayorista (> $100M)'
                WHEN Compra_Total >= 10000000 THEN 'Regular (> $10M)'
                ELSE 'Minorista (< $10M)'
            END
            ORDER BY SUM(Compra_Total) DESC
            """,
        ),
        # Colloquial Top Customer Variation
        (
            "Dame los clientes top por facturación este mes",
            """
            SELECT TOP 10
                TercerosNombres AS Cliente,
                SUM(TotalMasIva) AS Facturacion_Total,
                COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS Numero_Compras,
                SUM(TotalMasIva) / NULLIF(COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)), 0) AS Ticket_Promedio
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND Fecha >= DATEADD(MONTH, -1, GETDATE())
            AND NULLIF(LTRIM(RTRIM(COALESCE(TercerosNombres, ''))), '') IS NOT NULL
            GROUP BY TercerosNombres
            ORDER BY Facturacion_Total DESC
            """,
        ),
        # Inventory Velocity / Slow Movers
        (
            "Productos de baja rotación en los últimos 90 días",
            """
            SELECT TOP 20
                ArticulosCodigo AS Codigo_Producto,
                ArticulosNombre AS Producto,
                SUM(Cantidad) AS Unidades_Vendidas,
                COUNT(*) AS Numero_Transacciones,
                MAX(Fecha) AS Ultima_Venta
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND Fecha >= DATEADD(DAY, -90, GETDATE())
            AND NULLIF(LTRIM(RTRIM(COALESCE(ArticulosNombre, ''))), '') IS NOT NULL
            GROUP BY ArticulosCodigo, ArticulosNombre
            HAVING SUM(Cantidad) > 0
            ORDER BY Unidades_Vendidas ASC, Ultima_Venta ASC
            """,
        ),
        # Brand / Provider Ambiguity
        (
            "Margen por marca o proveedor",
            """
            SELECT TOP 15
                COALESCE(NULLIF(LTRIM(RTRIM(proveedor)), ''), NULLIF(LTRIM(RTRIM(marca)), ''), 'SIN MARCA') AS Marca_Proveedor,
                SUM(TotalMasIva) AS Ventas_Totales,
                SUM(TotalSinIva - ValorCosto) AS Ganancia,
                AVG((TotalSinIva - ValorCosto) * 100.0 / NULLIF(TotalSinIva, 0)) AS Margen_Promedio_Pct,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY COALESCE(NULLIF(LTRIM(RTRIM(proveedor)), ''), NULLIF(LTRIM(RTRIM(marca)), ''), 'SIN MARCA')
            ORDER BY Ganancia DESC
            """,
        ),
        # Geographic Segmentation
        (
            "Ventas por departamento y ciudad",
            """
            SELECT TOP 20
                departamento AS Departamento,
                ciudad AS Ciudad,
                SUM(TotalMasIva) AS Ventas_Totales,
                SUM(TotalSinIva - ValorCosto) AS Ganancia,
                COUNT(DISTINCT TercerosNombres) AS Clientes_Unicos
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND YEAR(Fecha) = YEAR(GETDATE())
            AND NULLIF(LTRIM(RTRIM(COALESCE(departamento, ''))), '') IS NOT NULL
            AND NULLIF(LTRIM(RTRIM(COALESCE(ciudad, ''))), '') IS NOT NULL
            GROUP BY departamento, ciudad
            ORDER BY Ventas_Totales DESC
            """,
        ),
        # Seasonal Pattern
        (
            "Patrón estacional de ventas por mes en los últimos 24 meses",
            """
            SELECT
                MONTH(Fecha) AS Mes,
                DATENAME(MONTH, Fecha) AS Nombre_Mes,
                SUM(TotalMasIva) AS Ventas_Totales,
                SUM(TotalSinIva - ValorCosto) AS Ganancia,
                COUNT(*) AS Numero_Transacciones
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND Fecha >= DATEADD(MONTH, -24, GETDATE())
            GROUP BY MONTH(Fecha), DATENAME(MONTH, Fecha)
            ORDER BY Mes
            """,
        ),
        # Category vs Brand Clarification
        (
            "Ventas de la categoría CEMENTO GRIS comparadas por marca",
            """
            SELECT TOP 10
                COALESCE(NULLIF(LTRIM(RTRIM(proveedor)), ''), NULLIF(LTRIM(RTRIM(marca)), ''), 'SIN MARCA') AS Marca_Proveedor,
                SUM(TotalMasIva) AS Ventas_Totales,
                SUM(Cantidad) AS Unidades,
                SUM(TotalSinIva - ValorCosto) AS Ganancia
            FROM banco_datos
            WHERE DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
            AND UPPER(LTRIM(RTRIM(COALESCE(categoria, '')))) LIKE '%CEMENTO%GRIS%'
            AND YEAR(Fecha) = YEAR(GETDATE())
            GROUP BY COALESCE(NULLIF(LTRIM(RTRIM(proveedor)), ''), NULLIF(LTRIM(RTRIM(marca)), ''), 'SIN MARCA')
            ORDER BY Ventas_Totales DESC
            """,
        ),
    ]


def generate_training_data(
    table_name: str = "banco_datos",
    columns: Optional[List[str]] = None,
    include_common_queries: bool = True,
) -> List[Tuple[str, str]]:
    """
    Generate training data for a database table.

    Args:
        table_name: Name of the table
        columns: List of column names to include
        include_common_queries: Whether to include common query templates

    Returns:
        List of (question, sql) tuples
    """
    if columns is None:
        columns = [
            "Fecha",
            "TotalMasIva",
            "TotalSinIva",
            "ValorCosto",
            "Cantidad",
            "TercerosNombres",
            "ArticulosNombre",
            "ArticulosCodigo",
            "DocumentosCodigo",
            "categoria",
            "subcategoria",
            "VendedorFactura",
            "vendedor_codigo",
            "VendedorAsignado",
            "proveedor",
            "marca",
        ]

    examples = []

    if include_common_queries:
        rev_query = (
            f"SELECT SUM(TotalMasIva) AS Total_Revenue FROM {table_name} "
            f"WHERE {DOC_EXCLUSION_FILTER}"
        )
        examples.append((f"Total revenue from {table_name}", rev_query))

    return examples


def get_default_training_examples() -> List[Tuple[str, str]]:
    """
    Backward compatibility alias for get_phase1_training_examples().
    Returns Phase 1 training examples.
    """
    return get_phase1_training_examples()


def full_training(vn, schema_name: str = "SmartBusiness"):
    """
    Perform full training: schema + examples.

    Args:
        vn: Vanna instance to train
        schema_name: Name of the database schema
    """
    train_on_schema(vn, schema_name)
    train_on_j3system_schema(vn, schema_name=os.getenv("DB_NAME_J3SYSTEM", "J3System"))

    examples = get_phase1_training_examples()
    examples.extend(get_j3system_training_examples())
    external_path = os.getenv("AUTORESEARCH_TRAINING_FILE", "").strip()
    if external_path:
        external_examples = load_autoresearch_training_examples(external_path)
        if external_examples:
            print(
                f"\nLoaded {len(external_examples)} external AutoResearch examples from {external_path}"
            )
            examples.extend(external_examples)
        else:
            print(f"\nNo valid external AutoResearch examples found at {external_path}")

    train_with_examples(vn, examples)
    print(
        f"✓ Full training complete – Vanna's ready to query {schema_name} like a pro!"
    )
