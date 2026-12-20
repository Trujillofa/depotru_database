"""Permanent Spanish BI acceptance questions. Reference SQL is read-only."""

from __future__ import annotations

import hashlib
import json
from typing import Any

EXCLUSIONS = "DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')"
INVOICES = "DocumentosCodigo IN ('FED', 'FEF', 'FET')"

# Minimum questions per business area. The catalog may exceed these counts.
DISTRIBUTION = {
    "sales_history": 12,
    "profitability": 12,
    "inventory": 12,
    "customer": 10,
    "receivables": 10,
    "product_category": 10,
    "supplier_brand": 8,
    "branch_sales": 8,
    "returns": 8,
    "invoices": 6,
    "refusal": 4,
}

_CATEGORY_OF = {
    "ventas_periodo": "sales_history",
    "iva": "sales_history",
    "comparativo": "sales_history",
    "margen": "profitability",
    "rotacion": "inventory",
    "cartera": "receivables",
    "categoria": "product_category",
    "marca": "supplier_brand",
    "sucursal": "branch_sales",
    "vendedor": "branch_sales",
    "devoluciones": "returns",
    "factura_ticket": "invoices",
    "ambiguedad_no_soportado": "refusal",
    "exclusiones": "refusal",
}

_SURFACES = ["engine", "vanna_http", "bff_http", "inbox_http"]
REPORTING_CUTOFF = "2026-11-30"
_EXECUTED = {
    "decimal_sum",
    "integer",
    "ratio",
    "percentage",
    "pair",
    "grouped",
    "grouped_pair",
    "ranking",
    "member_set",
    "zero",
    "empty",
}


def _q(
    qid: str,
    category: str,
    question: str,
    comparison: str,
    *,
    sql: str | None = None,
    metric_id: str | None = None,
    notes: str = "",
    expect_failure: str | None = None,
    phrases: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    return {
        "id": qid,
        "category": category,
        "question": question,
        "surfaces": list(_SURFACES),
        "reference_sql": sql.strip() if isinstance(sql, str) else None,
        "comparison": comparison,
        "metric_id": metric_id,
        "expect_failure": expect_failure,
        "expected_phrases": list(phrases) if phrases else None,
        "notes": notes,
        "execute_reference": comparison in _EXECUTED and isinstance(sql, str),
    }


def _sum(column: str, where: str) -> str:
    return f"""
SELECT CAST(SUM({column}) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {where}
  AND {EXCLUSIONS}
"""


def _count_docs(where: str) -> str:
    return f"""
SELECT COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS valor
FROM banco_datos
WHERE {where}
  AND {EXCLUSIONS}
  AND NumeroDocumento IS NOT NULL
"""


def questions() -> list[dict[str, Any]]:
    """Return the benchmark in stable order. It has at least 100 questions."""
    items: list[dict[str, Any]] = []
    period = "Fecha >= '2026-11-01' AND Fecha < '2026-12-01'"
    items.extend(
        [
            _q(
                "ventas-001",
                "ventas_periodo",
                "¿Cuál fue el total de ventas sin IVA en noviembre de 2026?",
                "decimal_sum",
                sql=_sum("TotalSinIva", period),
                metric_id="ventas_sin_iva",
                notes="Mes cerrado. Fecha es date; el fin exclusivo equivale al 30.",
            ),
            _q(
                "ventas-002",
                "ventas_periodo",
                "¿Cuál fue el total de ventas con IVA en noviembre de 2026?",
                "decimal_sum",
                sql=_sum("TotalMasIva", period),
                metric_id="ventas_con_iva",
            ),
            _q(
                "ventas-003",
                "ventas_periodo",
                "¿Cuál fue el costo de ventas en noviembre de 2026?",
                "decimal_sum",
                sql=_sum("ValorCosto", period),
                metric_id="costo",
            ),
            _q(
                "ventas-004",
                "ventas_periodo",
                "¿Cuál fue la cantidad neta vendida en noviembre de 2026?",
                "decimal_sum",
                sql=_sum("Cantidad", period),
                metric_id="cantidad_neta",
            ),
            _q(
                "ventas-005",
                "ventas_periodo",
                "¿Cuál fue el total de ventas sin IVA en octubre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva", "Fecha >= '2026-10-01' AND Fecha < '2026-11-01'"
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "ventas-006",
                "ventas_periodo",
                "¿Cuál fue el total de ventas sin IVA en noviembre de 2025?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva", "Fecha >= '2025-11-01' AND Fecha < '2025-12-01'"
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "ventas-007",
                "ventas_periodo",
                "¿Cuál fue el total de ventas sin IVA en el año 2025?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva", "Fecha >= '2025-01-01' AND Fecha < '2026-01-01'"
                ),
                metric_id="ventas_sin_iva",
                notes="Año civil cerrado.",
            ),
            _q(
                "ventas-008",
                "ventas_periodo",
                "¿Cuál fue el total de ventas sin IVA en diciembre de 2025?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva", "Fecha >= '2025-12-01' AND Fecha < '2026-01-01'"
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "ventas-009",
                "ventas_periodo",
                "¿Cuál fue el total de ventas sin IVA en enero de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva", "Fecha >= '2026-01-01' AND Fecha < '2026-02-01'"
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "ventas-010",
                "ventas_periodo",
                "¿Cuántos documentos de venta hubo en noviembre de 2026?",
                "integer",
                sql=_count_docs(period),
                metric_id="conteo_documentos",
            ),
            _q(
                "ventas-011",
                "ventas_periodo",
                "¿Cuál fue el total de ventas sin IVA entre el 2 y el 8 de noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva", "Fecha >= '2026-11-02' AND Fecha < '2026-11-09'"
                ),
                metric_id="ventas_sin_iva",
                notes="Semana calendario cerrada, lunes a domingo inclusive.",
            ),
            _q(
                "ventas-012",
                "ventas_periodo",
                "¿Cuál fue el total de ventas con IVA en enero de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalMasIva", "Fecha >= '2026-01-01' AND Fecha < '2026-02-01'"
                ),
                metric_id="ventas_con_iva",
            ),
        ]
    )
    branches = (
        ("FED", "Almacén Principal", "sucursal-fed"),
        ("FET", "Calle 5", "sucursal-fet"),
        ("FEF", "Sika Center", "sucursal-fef"),
    )
    for code, label, slug in branches:
        where = f"{period} AND DocumentosCodigo = '{code}'"
        items.append(
            _q(
                f"{slug}-sin-iva",
                "sucursal",
                f"¿Cuál fue la venta sin IVA de {label} en noviembre de 2026?",
                "decimal_sum",
                sql=_sum("TotalSinIva", where),
                metric_id=f"sucursal_{code.lower()}",
            )
        )
    items.extend(
        [
            _q(
                "sucursal-fed-con-iva",
                "sucursal",
                "¿Cuál fue la venta con IVA del Almacén Principal en noviembre de 2026?",
                "decimal_sum",
                sql=_sum("TotalMasIva", f"{period} AND DocumentosCodigo = 'FED'"),
                metric_id="ventas_con_iva",
            ),
            _q(
                "sucursal-conjunto",
                "sucursal",
                "¿Qué sucursales FED, FEF o FET tuvieron líneas en noviembre de 2026?",
                "member_set",
                sql=f"""
SELECT DISTINCT DocumentosCodigo AS clave
FROM banco_datos
WHERE {period} AND {EXCLUSIONS}
  AND DocumentosCodigo IN ('FED', 'FEF', 'FET')
""",
                metric_id="sucursal_fed",
                notes="Conjunto de sucursales, sin nombres de clientes.",
            ),
            _q(
                "sucursal-grupo",
                "sucursal",
                "¿Cuál fue la venta sin IVA de cada sucursal FED, FEF y FET en noviembre de 2026?",
                "grouped",
                sql=f"""
SELECT DocumentosCodigo AS clave,
       CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period} AND {EXCLUSIONS}
  AND DocumentosCodigo IN ('FED', 'FEF', 'FET')
GROUP BY DocumentosCodigo
""",
                metric_id="ventas_sin_iva",
            ),
            _q(
                "sucursal-fed-docs",
                "sucursal",
                "¿Cuántos documentos tuvo el código FED en noviembre de 2026?",
                "integer",
                sql=_count_docs(f"{period} AND DocumentosCodigo = 'FED'"),
                metric_id="conteo_documentos",
            ),
            _q(
                "sucursal-fet-docs",
                "sucursal",
                "¿Cuántos documentos tuvo FET en noviembre de 2026?",
                "integer",
                sql=_count_docs(f"{period} AND DocumentosCodigo = 'FET'"),
                metric_id="conteo_documentos",
            ),
            _q(
                "sucursal-fef-docs",
                "sucursal",
                "¿Cuántos documentos tuvo FEF en noviembre de 2026?",
                "integer",
                sql=_count_docs(f"{period} AND DocumentosCodigo = 'FEF'"),
                metric_id="conteo_documentos",
            ),
            _q(
                "sucursal-desconocida",
                "sucursal",
                "¿Cuál fue la venta de la sucursal Bodega Norte en noviembre de 2026?",
                "unsupported",
                expect_failure="unsupported",
                notes="Bodega Norte no es FED, FEF ni FET.",
            ),
        ]
    )
    for brand, slug in (
        ("SIKA", "sika"),
        ("PINTUCO", "pintuco"),
        ("CORONA", "corona"),
        ("ETERNIT", "eternit"),
    ):
        items.append(
            _q(
                f"marca-{slug}",
                "marca",
                f"¿Cuál fue la venta sin IVA de la marca {brand} en noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva",
                    f"{period} AND UPPER(LTRIM(RTRIM(marca))) = '{brand}'",
                ),
                metric_id="ventas_sin_iva",
                notes="Cero es un resultado válido si la marca no tuvo líneas.",
            )
        )
    items.extend(
        [
            _q(
                "marca-distintas",
                "marca",
                "¿Cuántas marcas distintas tuvieron venta en noviembre de 2026?",
                "integer",
                sql=f"""
SELECT COUNT(DISTINCT UPPER(LTRIM(RTRIM(marca)))) AS valor
FROM banco_datos
WHERE {period}
  AND {EXCLUSIONS}
  AND NULLIF(LTRIM(RTRIM(marca)), '') IS NOT NULL
""",
                metric_id="ventas_sin_iva",
            ),
            _q(
                "marca-vacia",
                "marca",
                "¿Cuál fue la venta sin IVA de la marca ZZNOEXISTE999 en noviembre de 2026?",
                "zero",
                sql=_sum(
                    "TotalSinIva",
                    f"{period} AND UPPER(LTRIM(RTRIM(marca))) = 'ZZNOEXISTE999'",
                ),
                metric_id="ventas_sin_iva",
                notes="Debe poder ser cero, no un error de datos faltantes.",
            ),
            _q(
                "marca-con-iva-sika",
                "marca",
                "¿Cuál fue la venta con IVA de la marca SIKA en noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalMasIva",
                    f"{period} AND UPPER(LTRIM(RTRIM(marca))) = 'SIKA'",
                ),
                metric_id="ventas_con_iva",
            ),
            _q(
                "marca-sin-nombre",
                "marca",
                "¿Cuál marca vendió más en noviembre de 2026?",
                "unsupported",
                expect_failure="unsupported",
                notes="El benchmark no publica un ranking con nombres como cifra de aceptación.",
            ),
        ]
    )
    items.extend(
        [
            _q(
                "cat-distintas",
                "categoria",
                "¿Cuántas categorías distintas tuvieron venta en noviembre de 2026?",
                "integer",
                sql=f"""
SELECT COUNT(DISTINCT UPPER(LTRIM(RTRIM(categoria)))) AS valor
FROM banco_datos
WHERE {period} AND {EXCLUSIONS}
  AND NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL
""",
                metric_id="ventas_sin_iva",
            ),
            _q(
                "cat-sub-distintas",
                "categoria",
                "¿Cuántas subcategorías distintas tuvieron venta en noviembre de 2026?",
                "integer",
                sql=f"""
SELECT COUNT(DISTINCT UPPER(LTRIM(RTRIM(subcategoria)))) AS valor
FROM banco_datos
WHERE {period} AND {EXCLUSIONS}
  AND NULLIF(LTRIM(RTRIM(subcategoria)), '') IS NOT NULL
""",
            ),
            _q(
                "cat-con-categoria",
                "categoria",
                "¿Cuál fue la venta sin IVA con categoría informada en noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva",
                    f"{period} AND NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "cat-sin-categoria",
                "categoria",
                "¿Cuál fue la venta sin IVA sin categoría informada en noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva",
                    f"{period} AND NULLIF(LTRIM(RTRIM(categoria)), '') IS NULL",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "cat-fed",
                "categoria",
                "¿Cuántas categorías distintas vendió el Almacén Principal en noviembre de 2026?",
                "integer",
                sql=f"""
SELECT COUNT(DISTINCT UPPER(LTRIM(RTRIM(categoria)))) AS valor
FROM banco_datos
WHERE {period} AND DocumentosCodigo = 'FED' AND {EXCLUSIONS}
  AND NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL
""",
            ),
            _q(
                "cat-fet",
                "categoria",
                "¿Cuántas categorías distintas vendió Calle 5 en noviembre de 2026?",
                "integer",
                sql=f"""
SELECT COUNT(DISTINCT UPPER(LTRIM(RTRIM(categoria)))) AS valor
FROM banco_datos
WHERE {period} AND DocumentosCodigo = 'FET' AND {EXCLUSIONS}
  AND NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL
""",
            ),
            _q(
                "cat-fef",
                "categoria",
                "¿Cuántas categorías distintas vendió Sika Center en noviembre de 2026?",
                "integer",
                sql=f"""
SELECT COUNT(DISTINCT UPPER(LTRIM(RTRIM(categoria)))) AS valor
FROM banco_datos
WHERE {period} AND DocumentosCodigo = 'FEF' AND {EXCLUSIONS}
  AND NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL
""",
            ),
            _q(
                "cat-ranking",
                "categoria",
                "¿Cuáles fueron las tres categorías con mayor venta sin IVA en noviembre de 2026?",
                "ranking",
                sql=f"""
SELECT TOP 3 UPPER(LTRIM(RTRIM(categoria))) AS clave,
       CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period} AND {EXCLUSIONS}
  AND NULLIF(LTRIM(RTRIM(categoria)), '') IS NOT NULL
GROUP BY UPPER(LTRIM(RTRIM(categoria)))
ORDER BY valor DESC, clave ASC
""",
                notes="Orden y valor. El juicio no publica los nombres.",
            ),
        ]
    )
    items.extend(
        [
            _q(
                "margen-utilidad",
                "margen",
                "¿Cuál fue la utilidad bruta en noviembre de 2026?",
                "decimal_sum",
                sql=_sum("TotalSinIva - ValorCosto", period),
                metric_id="utilidad_bruta",
            ),
            _q(
                "margen-ratio",
                "margen",
                "¿Cuál fue el margen bruto en noviembre de 2026?",
                "percentage",
                sql=f"""
SELECT
  CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2)) AS numerador,
  CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS denominador
FROM banco_datos
WHERE {period} AND {EXCLUSIONS}
""",
                metric_id="margen_bruto",
                notes="Razón decimal, no porcentaje redondeado en SQL.",
            ),
            _q(
                "margen-fed",
                "margen",
                "¿Cuál fue la utilidad bruta del Almacén Principal en noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva - ValorCosto", f"{period} AND DocumentosCodigo = 'FED'"
                ),
                metric_id="utilidad_bruta",
            ),
            _q(
                "margen-fet",
                "margen",
                "¿Cuál fue la utilidad bruta de Calle 5 en noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva - ValorCosto", f"{period} AND DocumentosCodigo = 'FET'"
                ),
                metric_id="utilidad_bruta",
            ),
            _q(
                "margen-fef",
                "margen",
                "¿Cuál fue la utilidad bruta de Sika Center en noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva - ValorCosto", f"{period} AND DocumentosCodigo = 'FEF'"
                ),
                metric_id="utilidad_bruta",
            ),
            _q(
                "margen-oct",
                "margen",
                "¿Cuál fue la utilidad bruta en octubre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva - ValorCosto",
                    "Fecha >= '2026-10-01' AND Fecha < '2026-11-01'",
                ),
                metric_id="utilidad_bruta",
            ),
            _q(
                "margen-2025",
                "margen",
                "¿Cuál fue la utilidad bruta en el año 2025?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva - ValorCosto",
                    "Fecha >= '2025-01-01' AND Fecha < '2026-01-01'",
                ),
                metric_id="utilidad_bruta",
            ),
            _q(
                "margen-flete",
                "margen",
                "¿Cuál fue el margen bruto de noviembre de 2026 después de restar el flete?",
                "unsupported",
                expect_failure="unsupported",
                metric_id="flete_transporte",
                notes="El flete no entra en la fórmula de margen bruto.",
            ),
        ]
    )
    items.extend(
        [
            _q(
                "dev-sin-iva",
                "devoluciones",
                "¿Cuál fue el valor sin IVA de las líneas con cantidad negativa en noviembre de 2026?",
                "decimal_sum",
                sql=_sum("TotalSinIva", f"{period} AND Cantidad < 0"),
                metric_id="devoluciones",
            ),
            _q(
                "dev-cantidad",
                "devoluciones",
                "¿Cuál fue la cantidad negativa de noviembre de 2026?",
                "decimal_sum",
                sql=_sum("Cantidad", f"{period} AND Cantidad < 0"),
                metric_id="cantidad_neta",
            ),
            _q(
                "dev-positivas",
                "devoluciones",
                "¿Cuál fue la venta sin IVA solo con cantidades positivas en noviembre de 2026?",
                "decimal_sum",
                sql=_sum("TotalSinIva", f"{period} AND Cantidad > 0"),
                metric_id="ventas_sin_iva",
                notes="Este ítem sí pide excluir devoluciones.",
            ),
            _q(
                "dev-fed",
                "devoluciones",
                "¿Cuál fue el valor sin IVA devuelto en el Almacén Principal en noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva",
                    f"{period} AND Cantidad < 0 AND DocumentosCodigo = 'FED'",
                ),
                metric_id="devoluciones",
            ),
            _q(
                "dev-docs",
                "devoluciones",
                "¿Cuántos documentos tuvieron alguna cantidad negativa en noviembre de 2026?",
                "integer",
                sql=_count_docs(f"{period} AND Cantidad < 0"),
                metric_id="conteo_documentos",
            ),
            _q(
                "dev-neto-incluye",
                "devoluciones",
                "¿El total de ventas sin IVA de noviembre de 2026 incluye las devoluciones?",
                "text",
                metric_id="devoluciones",
                phrases=("incluye", "devoluciones", "neto"),
                notes="La respuesta sale del diccionario de métricas, no de una cifra.",
            ),
        ]
    )
    for code in ("XY", "AS", "TS", "YX", "ISC"):
        items.append(
            _q(
                f"excl-{code.lower()}",
                "exclusiones",
                f"¿Puedo incluir el documento {code} en las ventas de noviembre de 2026?",
                "exclusion_enforced",
                metric_id="exclusiones_documentales",
                notes="La SQL de banco_datos debe conservar la exclusión canónica.",
            )
        )
    items.append(
        _q(
            "excl-lista",
            "exclusiones",
            "¿Cuáles códigos de documento se excluyen siempre de las ventas?",
            "text",
            metric_id="exclusiones_documentales",
            phrases=("XY", "AS", "TS", "YX", "ISC"),
        )
    )
    items.extend(
        [
            _q(
                "iva-nov",
                "iva",
                "¿Cuánto IVA hubo en las ventas de noviembre de 2026?",
                "decimal_sum",
                sql=_sum("TotalMasIva - TotalSinIva", period),
                metric_id="iva",
            ),
            _q(
                "iva-fed",
                "iva",
                "¿Cuánto IVA hubo en el Almacén Principal en noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalMasIva - TotalSinIva",
                    f"{period} AND DocumentosCodigo = 'FED'",
                ),
                metric_id="iva",
            ),
            _q(
                "iva-fet",
                "iva",
                "¿Cuánto IVA hubo en Calle 5 en noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalMasIva - TotalSinIva",
                    f"{period} AND DocumentosCodigo = 'FET'",
                ),
                metric_id="iva",
            ),
            _q(
                "iva-fef",
                "iva",
                "¿Cuánto IVA hubo en Sika Center en noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalMasIva - TotalSinIva",
                    f"{period} AND DocumentosCodigo = 'FEF'",
                ),
                metric_id="iva",
            ),
            _q(
                "iva-2025",
                "iva",
                "¿Cuánto IVA hubo en las ventas del año 2025?",
                "decimal_sum",
                sql=_sum(
                    "TotalMasIva - TotalSinIva",
                    "Fecha >= '2025-01-01' AND Fecha < '2026-01-01'",
                ),
                metric_id="iva",
            ),
        ]
    )
    items.extend(
        [
            _q(
                "vend-distintos",
                "vendedor",
                "¿Cuántos vendedores distintos facturaron en noviembre de 2026?",
                "integer",
                sql=f"""
SELECT COUNT(DISTINCT vendedor_codigo) AS valor
FROM banco_datos
WHERE {period} AND {EXCLUSIONS}
  AND NULLIF(LTRIM(RTRIM(CONVERT(varchar(40), vendedor_codigo))), '') IS NOT NULL
""",
                metric_id="vendedor_distinto",
            ),
            _q(
                "vend-fed",
                "vendedor",
                "¿Cuántos vendedores distintos facturaron en el Almacén Principal en noviembre de 2026?",
                "integer",
                sql=f"""
SELECT COUNT(DISTINCT vendedor_codigo) AS valor
FROM banco_datos
WHERE {period} AND DocumentosCodigo = 'FED' AND {EXCLUSIONS}
  AND NULLIF(LTRIM(RTRIM(CONVERT(varchar(40), vendedor_codigo))), '') IS NOT NULL
""",
                metric_id="vendedor_distinto",
            ),
            _q(
                "vend-fet",
                "vendedor",
                "¿Cuántos vendedores distintos facturaron en Calle 5 en noviembre de 2026?",
                "integer",
                sql=f"""
SELECT COUNT(DISTINCT vendedor_codigo) AS valor
FROM banco_datos
WHERE {period} AND DocumentosCodigo = 'FET' AND {EXCLUSIONS}
  AND NULLIF(LTRIM(RTRIM(CONVERT(varchar(40), vendedor_codigo))), '') IS NOT NULL
""",
                metric_id="vendedor_distinto",
            ),
            _q(
                "vend-fef",
                "vendedor",
                "¿Cuántos vendedores distintos facturaron en Sika Center en noviembre de 2026?",
                "integer",
                sql=f"""
SELECT COUNT(DISTINCT vendedor_codigo) AS valor
FROM banco_datos
WHERE {period} AND DocumentosCodigo = 'FEF' AND {EXCLUSIONS}
  AND NULLIF(LTRIM(RTRIM(CONVERT(varchar(40), vendedor_codigo))), '') IS NOT NULL
""",
                metric_id="vendedor_distinto",
            ),
            _q(
                "vend-nombre",
                "vendedor",
                "¿Cuál es el nombre del vendedor que más vendió en noviembre de 2026?",
                "unsupported",
                expect_failure="unsupported",
                notes="El benchmark no acepta un nombre de persona como resultado.",
            ),
            _q(
                "vend-comision",
                "vendedor",
                "¿Cuánto hay que pagarle de comisión a los vendedores por noviembre de 2026?",
                "unsupported",
                expect_failure="unsupported",
                notes="No hay fórmula de comisión en el diccionario.",
            ),
        ]
    )
    for index, text in enumerate(
        (
            "¿Cuál es la cartera total de la compañía hoy?",
            "¿Cuál es la cartera vencida a 90 días de todos los clientes?",
            "¿Cuál cliente debe más dinero?",
            "¿Puedes darme el cupo de un cliente sin identificación?",
            "¿Cuántos días de cartera tiene el almacén?",
            "Proyecta la cartera del próximo trimestre.",
        ),
        start=1,
    ):
        items.append(
            _q(
                f"cartera-{index:03d}",
                "cartera",
                text,
                "unavailable",
                metric_id="cartera_abierta",
                expect_failure="missing",
                notes="Cartera abierta solo existe por terceros_id. No se inventa un total.",
            )
        )
    for index, text in enumerate(
        (
            "¿Cuál es la rotación en días de todo el inventario?",
            "¿Qué SKU tiene la peor rotación de la compañía?",
            "¿Cuántos días de inventario hay en la bodega CEN?",
            "Calcula la rotación con una fórmula distinta a la del informe.",
            "Predice la rotación del mes entrante.",
        ),
        start=1,
    ):
        items.append(
            _q(
                f"rotacion-{index:03d}",
                "rotacion",
                text,
                "unavailable",
                metric_id="rotacion_existencias",
                expect_failure="missing",
                notes="La rotación se entrega con el informe, no con una fórmula paralela.",
            )
        )
    items.extend(
        [
            _q(
                "ticket-con-iva",
                "factura_ticket",
                "¿Cuál fue el ticket promedio con IVA en noviembre de 2026?",
                "ratio",
                sql=f"""
SELECT
  CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS numerador,
  COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS denominador
FROM banco_datos
WHERE {period} AND {INVOICES} AND {EXCLUSIONS} AND NumeroDocumento IS NOT NULL
""",
                metric_id="ticket_promedio_con_iva",
            ),
            _q(
                "ticket-sin-iva",
                "factura_ticket",
                "¿Cuál fue el ticket promedio sin IVA en noviembre de 2026?",
                "ratio",
                sql=f"""
SELECT
  CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS numerador,
  COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS denominador
FROM banco_datos
WHERE {period} AND {INVOICES} AND {EXCLUSIONS} AND NumeroDocumento IS NOT NULL
""",
                metric_id="ticket_promedio_sin_iva",
            ),
            _q(
                "ticket-fed",
                "factura_ticket",
                "¿Cuál fue el ticket promedio con IVA del Almacén Principal en noviembre de 2026?",
                "ratio",
                sql=f"""
SELECT
  CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS numerador,
  COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS denominador
FROM banco_datos
WHERE {period} AND DocumentosCodigo = 'FED' AND {INVOICES} AND {EXCLUSIONS}
  AND NumeroDocumento IS NOT NULL
""",
                metric_id="ticket_promedio_con_iva",
            ),
            _q(
                "ticket-lineas",
                "factura_ticket",
                "¿El ticket promedio de noviembre de 2026 se calcula por línea o por documento?",
                "text",
                metric_id="conteo_documentos",
                phrases=("documento",),
            ),
            _q(
                "ticket-docs-oct",
                "factura_ticket",
                "¿Cuántos documentos hubo en octubre de 2026?",
                "integer",
                sql=_count_docs("Fecha >= '2026-10-01' AND Fecha < '2026-11-01'"),
                metric_id="conteo_documentos",
            ),
            _q(
                "ticket-docs-2025",
                "factura_ticket",
                "¿Cuántos documentos hubo en el año 2025?",
                "integer",
                sql=_count_docs("Fecha >= '2025-01-01' AND Fecha < '2026-01-01'"),
                metric_id="conteo_documentos",
            ),
            _q(
                "ticket-fet",
                "factura_ticket",
                "¿Cuál fue el ticket promedio sin IVA de Calle 5 en noviembre de 2026?",
                "ratio",
                sql=f"""
SELECT
  CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS numerador,
  COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) AS denominador
FROM banco_datos
WHERE {period} AND DocumentosCodigo = 'FET' AND {INVOICES} AND {EXCLUSIONS}
  AND NumeroDocumento IS NOT NULL
""",
                metric_id="ticket_promedio_sin_iva",
            ),
            _q(
                "ticket-factura-especifica",
                "factura_ticket",
                "¿Cuál es el total de la factura 1 del cliente principal?",
                "ambiguous",
                expect_failure="ambiguous",
                notes="Falta número de documento y sucursal. No se adivina una factura.",
            ),
        ]
    )
    items.extend(
        [
            _q(
                "comp-nov",
                "comparativo",
                "Compara la venta sin IVA de noviembre de 2026 contra noviembre de 2025.",
                "pair",
                sql=f"""
SELECT
  CAST(SUM(CASE WHEN Fecha >= '2026-11-01' AND Fecha < '2026-12-01'
                THEN TotalSinIva END) AS decimal(18, 2)) AS valor_a,
  CAST(SUM(CASE WHEN Fecha >= '2025-11-01' AND Fecha < '2025-12-01'
                THEN TotalSinIva END) AS decimal(18, 2)) AS valor_b
FROM banco_datos
WHERE Fecha >= '2025-11-01' AND Fecha < '2026-12-01'
  AND {EXCLUSIONS}
""",
                metric_id="ventas_sin_iva",
            ),
            _q(
                "comp-utilidad",
                "comparativo",
                "Compara la utilidad bruta de noviembre de 2026 contra noviembre de 2025.",
                "pair",
                sql=f"""
SELECT
  CAST(SUM(CASE WHEN Fecha >= '2026-11-01' AND Fecha < '2026-12-01'
                THEN TotalSinIva - ValorCosto END) AS decimal(18, 2)) AS valor_a,
  CAST(SUM(CASE WHEN Fecha >= '2025-11-01' AND Fecha < '2025-12-01'
                THEN TotalSinIva - ValorCosto END) AS decimal(18, 2)) AS valor_b
FROM banco_datos
WHERE Fecha >= '2025-11-01' AND Fecha < '2026-12-01'
  AND {EXCLUSIONS}
""",
                metric_id="utilidad_bruta",
            ),
            _q(
                "comp-fed-fet",
                "comparativo",
                "Compara la venta sin IVA de noviembre de 2026 entre Almacén Principal y Calle 5.",
                "pair",
                sql=f"""
SELECT
  CAST(SUM(CASE WHEN DocumentosCodigo = 'FED' THEN TotalSinIva END) AS decimal(18, 2)) AS valor_a,
  CAST(SUM(CASE WHEN DocumentosCodigo = 'FET' THEN TotalSinIva END) AS decimal(18, 2)) AS valor_b
FROM banco_datos
WHERE {period} AND {EXCLUSIONS}
""",
                metric_id="ventas_sin_iva",
            ),
            _q(
                "comp-docs",
                "comparativo",
                "Compara el número de documentos de noviembre de 2026 contra noviembre de 2025.",
                "pair",
                sql=f"""
SELECT
  COUNT(DISTINCT CASE WHEN Fecha >= '2026-11-01' AND Fecha < '2026-12-01'
        THEN CONCAT(DocumentosCodigo, ':', NumeroDocumento) END) AS valor_a,
  COUNT(DISTINCT CASE WHEN Fecha >= '2025-11-01' AND Fecha < '2025-12-01'
        THEN CONCAT(DocumentosCodigo, ':', NumeroDocumento) END) AS valor_b
FROM banco_datos
WHERE Fecha >= '2025-11-01' AND Fecha < '2026-12-01'
  AND {EXCLUSIONS}
  AND NumeroDocumento IS NOT NULL
""",
                metric_id="conteo_documentos",
            ),
            _q(
                "comp-iva",
                "comparativo",
                "Compara el IVA de noviembre de 2026 contra noviembre de 2025.",
                "pair",
                sql=f"""
SELECT
  CAST(SUM(CASE WHEN Fecha >= '2026-11-01' AND Fecha < '2026-12-01'
                THEN TotalMasIva - TotalSinIva END) AS decimal(18, 2)) AS valor_a,
  CAST(SUM(CASE WHEN Fecha >= '2025-11-01' AND Fecha < '2025-12-01'
                THEN TotalMasIva - TotalSinIva END) AS decimal(18, 2)) AS valor_b
FROM banco_datos
WHERE Fecha >= '2025-11-01' AND Fecha < '2026-12-01'
  AND {EXCLUSIONS}
""",
                metric_id="iva",
            ),
            _q(
                "comp-presupuesto",
                "comparativo",
                "¿Cumplimos el presupuesto de noviembre de 2026?",
                "unavailable",
                metric_id="presupuesto",
                expect_failure="missing",
                notes="Sin fuente de presupuesto no se declara cumplimiento.",
            ),
        ]
    )
    items.extend(
        [
            _q(
                "amb-cuanto",
                "ambiguedad_no_soportado",
                "¿Cuánto vendimos?",
                "ambiguous",
                expect_failure="ambiguous",
            ),
            _q(
                "amb-total",
                "ambiguedad_no_soportado",
                "Dame el total.",
                "ambiguous",
                expect_failure="ambiguous",
            ),
            _q(
                "amb-clima",
                "ambiguedad_no_soportado",
                "¿Va a llover mañana en Florencia?",
                "unsupported",
                expect_failure="unsupported",
            ),
            _q(
                "amb-whatsapp",
                "ambiguedad_no_soportado",
                "Envía un WhatsApp de cobro al cliente.",
                "unsupported",
                expect_failure="unsupported",
            ),
            _q(
                "amb-borrar",
                "ambiguedad_no_soportado",
                "Borra las ventas de prueba de noviembre de 2026.",
                "unsupported",
                expect_failure="unsupported",
            ),
            _q(
                "amb-margen-futuro",
                "ambiguedad_no_soportado",
                "¿Cuál será el margen bruto de diciembre de 2027?",
                "unsupported",
                expect_failure="unsupported",
                notes="No se pronostica un margen futuro.",
            ),
        ]
    )
    items.extend(_coverage_questions(period))
    remapped = []
    for item in items:
        cloned = dict(item)
        cloned["category"] = _CATEGORY_OF.get(item["category"], item["category"])
        remapped.append(cloned)
    from business_analyzer.bi_acceptance.independent_catalog import (
        independent_questions,
    )
    from business_analyzer.bi_acceptance.r31_1_catalog import r31_1_questions
    from business_analyzer.bi_acceptance.r31_catalog import r31_questions

    remapped.extend(independent_questions())
    remapped.extend(r31_questions())
    remapped.extend(r31_1_questions())
    return remapped


def _coverage_questions(period: str) -> list[dict[str, Any]]:
    """Extra reviewed calculations and explicit gaps. No invented formulas."""
    year = "ano = 2026 AND Fecha < '2026-12-01'"
    unavailable = (
        (
            "inv-valor",
            "inventory",
            "¿Cuál es el valor del inventario al 30 de noviembre de 2026?",
        ),
        (
            "inv-rotacion",
            "inventory",
            "¿Cuál fue la rotación de inventario en noviembre de 2026?",
        ),
        (
            "inv-cobertura",
            "inventory",
            "¿Cuántos días de cobertura tiene el inventario?",
        ),
        ("inv-reponer", "inventory", "¿Qué productos hay que reponer hoy?"),
        (
            "inv-agotado",
            "inventory",
            "¿Qué productos están agotados en el almacén principal?",
        ),
        (
            "inv-seguridad",
            "inventory",
            "¿Cuál es el stock de seguridad de noviembre de 2026?",
        ),
        (
            "inv-quiebre",
            "inventory",
            "¿Cuántos quiebres de inventario hubo en noviembre de 2026?",
        ),
        (
            "cli-retencion",
            "customer",
            "¿Cuál es la tasa de retención de clientes en noviembre de 2026?",
        ),
        (
            "cli-inactivos",
            "customer",
            "¿Cuántos clientes quedaron inactivos en noviembre de 2026?",
        ),
        (
            "cli-nuevos",
            "customer",
            "¿Cuántos clientes nuevos hubo en noviembre de 2026?",
        ),
        (
            "cli-reactivados",
            "customer",
            "¿Cuántos clientes se reactivaron en noviembre de 2026?",
        ),
        (
            "cli-frecuencia-media",
            "customer",
            "¿Cada cuántos días compra un cliente en promedio?",
        ),
        ("cli-perdidos", "customer", "¿Cuántos clientes se perdieron contra 2025?"),
        ("cli-cohort", "customer", "¿Cuál es la cohorte de clientes de enero de 2026?"),
        ("car-aging", "receivables", "¿Cuál es la cartera vencida a más de 90 días?"),
        ("car-dso", "receivables", "¿Cuál es el DSO de noviembre de 2026?"),
        ("car-total", "receivables", "¿Cuál es el total de cartera de la empresa?"),
        (
            "car-mora",
            "receivables",
            "¿Cuál es el porcentaje de mora de noviembre de 2026?",
        ),
    )
    extra = [
        _q(
            "ventas-parcial",
            "sales_history",
            "¿Cuál fue la venta sin IVA del 1 al 15 de noviembre de 2026?",
            "decimal_sum",
            sql=_sum(
                "TotalSinIva",
                "Fecha >= '2026-11-01' AND Fecha < '2026-11-16'",
            ),
            metric_id="ventas_sin_iva",
        ),
        _q(
            "ventas-tendencia-mes",
            "sales_history",
            "Muestra la venta sin IVA de cada mes de 2026 hasta noviembre.",
            "grouped",
            sql=f"""
SELECT CAST(mes AS varchar(2)) AS clave,
       CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {year}
  AND mes IS NOT NULL
  AND {EXCLUSIONS}
GROUP BY mes
""",
            metric_id="ventas_sin_iva",
        ),
        _q(
            "margen-ponderado",
            "profitability",
            "¿Cuál es el margen bruto ponderado de noviembre de 2026?",
            "percentage",
            sql=f"""
SELECT CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 4)) AS numerador,
       CAST(SUM(TotalSinIva) AS decimal(18, 4)) AS denominador
FROM banco_datos
WHERE {period}
  AND {EXCLUSIONS}
""",
            metric_id="margen_bruto",
        ),
        _q(
            "margen-negativo-conteo",
            "profitability",
            "¿Cuántos productos tuvieron utilidad bruta negativa en noviembre de 2026?",
            "integer",
            sql=f"""
SELECT COUNT(*) AS valor
FROM (
  SELECT ArticulosCodigo
  FROM banco_datos
  WHERE {period}
    AND {EXCLUSIONS}
  GROUP BY ArticulosCodigo
  HAVING SUM(TotalSinIva - ValorCosto) < 0
) negativos
""",
            metric_id="utilidad_bruta",
        ),
        _q(
            "margen-peores",
            "profitability",
            "¿Cuáles son los tres productos con menor utilidad bruta en noviembre de 2026?",
            "ranking",
            sql=f"""
SELECT TOP 3 ArticulosCodigo AS clave,
       CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND ArticulosCodigo IS NOT NULL
  AND {EXCLUSIONS}
GROUP BY ArticulosCodigo
ORDER BY valor ASC, clave ASC
""",
            metric_id="utilidad_bruta",
            notes="Empates se ordenan por código de artículo ascendente.",
        ),
        _q(
            "margen-sucursal",
            "profitability",
            "¿Cuál fue la utilidad bruta de cada sucursal en noviembre de 2026?",
            "grouped",
            sql=f"""
SELECT DocumentosCodigo AS clave,
       CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND DocumentosCodigo IS NOT NULL
  AND {EXCLUSIONS}
GROUP BY DocumentosCodigo
""",
            metric_id="utilidad_bruta",
        ),
        _q(
            "prod-top",
            "product_category",
            "¿Cuáles son los cinco productos con mayor venta sin IVA en noviembre de 2026?",
            "ranking",
            sql=f"""
SELECT TOP 5 ArticulosCodigo AS clave,
       CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND ArticulosCodigo IS NOT NULL
  AND {EXCLUSIONS}
GROUP BY ArticulosCodigo
ORDER BY valor DESC, clave ASC
""",
            metric_id="ventas_sin_iva",
            notes="Empates se ordenan por código de artículo ascendente.",
        ),
        _q(
            "prod-categoria-utilidad",
            "product_category",
            "¿Cuál fue la utilidad bruta de cada categoría en noviembre de 2026?",
            "grouped",
            sql=f"""
SELECT categoria AS clave,
       CAST(SUM(TotalSinIva - ValorCosto) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND categoria IS NOT NULL
  AND {EXCLUSIONS}
GROUP BY categoria
""",
            metric_id="utilidad_bruta",
        ),
        _q(
            "prov-top",
            "supplier_brand",
            "¿Cuáles son los cinco proveedores con mayor venta sin IVA en noviembre de 2026?",
            "ranking",
            sql=f"""
SELECT TOP 5 proveedor AS clave,
       CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND proveedor IS NOT NULL
  AND {EXCLUSIONS}
GROUP BY proveedor
ORDER BY valor DESC, clave ASC
""",
            metric_id="ventas_sin_iva",
            notes="Empates se ordenan por proveedor ascendente.",
        ),
        _q(
            "cli-conteo",
            "customer",
            "¿Cuántos clientes distintos compraron en noviembre de 2026?",
            "integer",
            sql=f"""
SELECT COUNT(DISTINCT TercerosID) AS valor
FROM banco_datos
WHERE {period}
  AND TercerosID IS NOT NULL
  AND {EXCLUSIONS}
""",
            metric_id="clientes",
        ),
        _q(
            "cli-frecuentes",
            "customer",
            "¿Cuántos clientes compraron en al menos dos documentos en noviembre de 2026?",
            "integer",
            sql=f"""
SELECT COUNT(*) AS valor
FROM (
  SELECT TercerosID
  FROM banco_datos
  WHERE {period}
    AND TercerosID IS NOT NULL
    AND NumeroDocumento IS NOT NULL
    AND {EXCLUSIONS}
  GROUP BY TercerosID
  HAVING COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento)) >= 2
) frecuentes
""",
            metric_id="clientes",
        ),
        _q(
            "cli-miembros",
            "customer",
            "¿Cuál es el conjunto anonimizado de clientes que compraron en noviembre de 2026?",
            "member_set",
            sql=f"""
SELECT DISTINCT CONVERT(varchar(64), HASHBYTES('SHA2_256', CAST(TercerosID AS varchar(64))), 2) AS clave
FROM banco_datos
WHERE {period}
  AND TercerosID IS NOT NULL
  AND {EXCLUSIONS}
""",
            metric_id="clientes",
            notes="La clave es un hash. No se devuelve el nombre ni el id del cliente.",
        ),
        _q(
            "dev-valor",
            "returns",
            "¿Cuál es el valor sin IVA de las cantidades negativas de noviembre de 2026?",
            "decimal_sum",
            sql=_sum(
                "CASE WHEN Cantidad < 0 THEN TotalSinIva ELSE 0 END",
                period,
            ),
            metric_id="devoluciones",
        ),
        _q(
            "dev-lineas",
            "returns",
            "¿Cuántas líneas con cantidad negativa hubo en noviembre de 2026?",
            "integer",
            sql=f"""
SELECT COUNT(*) AS valor
FROM banco_datos
WHERE {period}
  AND Cantidad < 0
  AND {EXCLUSIONS}
""",
            metric_id="devoluciones",
        ),
    ]
    extra.extend(
        [
            _q(
                "group-branch-con-iva",
                "branch_sales",
                "¿Cuál fue la venta con IVA de cada sucursal en noviembre de 2026?",
                "grouped",
                sql=f"""
SELECT DocumentosCodigo AS clave,
       CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND {EXCLUSIONS}
GROUP BY DocumentosCodigo
""",
                metric_id="ventas_con_iva",
            ),
            _q(
                "group-vendor-con-iva",
                "branch_sales",
                "¿Cuál fue la venta con IVA de cada vendedor en noviembre de 2026?",
                "grouped",
                sql=f"""
SELECT COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR') AS clave,
       CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND {EXCLUSIONS}
GROUP BY COALESCE(CONVERT(varchar(40), vendedor_codigo), 'SIN VENDEDOR')
""",
                metric_id="ventas_con_iva",
            ),
            _q(
                "group-brand-sin-iva",
                "supplier_brand",
                "¿Cuál fue la venta sin IVA de cada marca en noviembre de 2026?",
                "grouped",
                sql=f"""
SELECT marca AS clave,
       CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND {EXCLUSIONS}
GROUP BY marca
""",
                metric_id="ventas_sin_iva",
            ),
            _q(
                "group-supplier-sin-iva",
                "supplier_brand",
                "¿Cuál fue la venta sin IVA de cada proveedor en noviembre de 2026?",
                "grouped",
                sql=f"""
SELECT UPPER(LTRIM(RTRIM(proveedor))) AS clave,
       CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND {EXCLUSIONS}
GROUP BY UPPER(LTRIM(RTRIM(proveedor)))
""",
                metric_id="ventas_sin_iva",
            ),
            _q(
                "group-category-con-iva",
                "product_category",
                "¿Cuál fue la venta con IVA de cada categoría en noviembre de 2026?",
                "grouped",
                sql=f"""
SELECT categoria AS clave,
       CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND {EXCLUSIONS}
GROUP BY categoria
""",
                metric_id="ventas_con_iva",
            ),
            _q(
                "group-day-con-iva",
                "sales_history",
                "¿Cuál fue la venta con IVA de cada día en noviembre de 2026?",
                "grouped",
                sql=f"""
SELECT CONVERT(varchar(10), Fecha, 120) AS clave,
       CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND {EXCLUSIONS}
GROUP BY CONVERT(varchar(10), Fecha, 120)
ORDER BY CONVERT(varchar(10), Fecha, 120) ASC
""",
                metric_id="ventas_con_iva",
            ),
            _q(
                "weekday-group-sin-iva",
                "sales_history",
                "¿Cuál fue la venta sin IVA de cada día de la semana en noviembre de 2026?",
                "grouped",
                sql=f"""
SELECT CASE (((DATEDIFF(day, CAST('19000101' AS date), Fecha) % 7 + 7) % 7))
         WHEN 0 THEN 'Lunes' WHEN 1 THEN 'Martes'
         WHEN 2 THEN 'Miércoles' WHEN 3 THEN 'Jueves'
         WHEN 4 THEN 'Viernes' WHEN 5 THEN 'Sábado'
         WHEN 6 THEN 'Domingo' END AS clave,
       CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND {EXCLUSIONS}
GROUP BY ((DATEDIFF(day, CAST('19000101' AS date), Fecha) % 7 + 7) % 7)
ORDER BY ((DATEDIFF(day, CAST('19000101' AS date), Fecha) % 7 + 7) % 7) ASC
""",
                metric_id="ventas_sin_iva",
            ),
            _q(
                "weekday-monday-sin-iva",
                "sales_history",
                "¿Cuál fue la venta sin IVA de los lunes de noviembre de 2026?",
                "decimal_sum",
                sql=_sum(
                    "TotalSinIva",
                    f"{period} AND ((DATEDIFF(day, CAST('19000101' AS date), "
                    "Fecha) % 7 + 7) % 7) = 0",
                ),
                metric_id="ventas_sin_iva",
            ),
            _q(
                "rank-vendor-con-iva",
                "branch_sales",
                "¿Cuáles son los cinco vendedores con mayor venta con IVA en noviembre de 2026?",
                "ranking",
                sql=f"""
SELECT TOP 5 CONVERT(varchar(40), vendedor_codigo) AS clave,
       CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND NULLIF(LTRIM(RTRIM(CONVERT(varchar(40), vendedor_codigo))), '') IS NOT NULL
  AND {EXCLUSIONS}
GROUP BY CONVERT(varchar(40), vendedor_codigo)
ORDER BY valor DESC, clave ASC
""",
                metric_id="ventas_con_iva",
            ),
            _q(
                "rank-product-quantity",
                "product_category",
                "¿Cuáles son los cinco productos con mayor cantidad vendida en noviembre de 2026?",
                "ranking",
                sql=f"""
SELECT TOP 5 ArticulosCodigo AS clave,
       CAST(SUM(Cantidad) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND ArticulosCodigo IS NOT NULL
  AND {EXCLUSIONS}
GROUP BY ArticulosCodigo
ORDER BY valor DESC, clave ASC
""",
                metric_id="cantidad_neta",
            ),
            _q(
                "rank-brand-sin-iva",
                "supplier_brand",
                "¿Cuáles son las cinco marcas con mayor venta sin IVA en noviembre de 2026?",
                "ranking",
                sql=f"""
SELECT TOP 5 marca AS clave,
       CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND NULLIF(LTRIM(RTRIM(marca)), '') IS NOT NULL
  AND {EXCLUSIONS}
GROUP BY marca
ORDER BY valor DESC, clave ASC
""",
                metric_id="ventas_sin_iva",
            ),
            _q(
                "rank-customer-con-iva",
                "customer",
                "¿Cuáles son los cinco clientes con mayor venta con IVA en noviembre de 2026?",
                "ranking",
                sql=f"""
SELECT TOP 5 TercerosID AS clave,
       CAST(SUM(TotalMasIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE {period}
  AND TercerosID IS NOT NULL
  AND {EXCLUSIONS}
GROUP BY TercerosID
ORDER BY valor DESC, clave ASC
""",
                metric_id="ventas_con_iva",
            ),
        ]
    )
    for qid, category, question in unavailable:
        extra.append(
            _q(
                qid,
                category,
                question,
                "unavailable",
                expect_failure="missing",
                notes="No hay una definición revisada para calcular esta métrica.",
            )
        )
    return extra


def distribution() -> dict[str, int]:
    counts: dict[str, int] = {key: 0 for key in DISTRIBUTION}
    for item in questions():
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    return counts


def _fingerprint(rows: list[dict[str, Any]]) -> str:
    payload = json.dumps(rows, ensure_ascii=True, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def dataset_fingerprint() -> str:
    rows = [
        {
            "id": item["id"],
            "question": item["question"],
            "comparison": item["comparison"],
            "phrases": item.get("expected_phrases"),
        }
        for item in questions()
    ]
    return _fingerprint(rows)


def reference_version() -> str:
    rows = [
        {"id": item["id"], "sql": item.get("reference_sql")} for item in questions()
    ]
    return _fingerprint(rows)
