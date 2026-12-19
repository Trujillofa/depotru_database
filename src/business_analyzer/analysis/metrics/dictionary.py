"""Canonical BI metric dictionary. Unavailable metrics have no invented formula."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from business_analyzer.analysis.manager_report.helpers import (
    BRANCH_STORES,
    EXCLUDED_CUSTOMERS,
    EXCLUDED_PRODUCT_NAMES,
)
from business_analyzer.core.website_warehouse_policy import WEBSITE_WAREHOUSE_DENYLIST
from depotru_kernel.documents import CANONICAL_EXCLUDED_DOCUMENT_CODES

BUSINESS_TIMEZONE = "America/Bogota"
# Live INFORMATION_SCHEMA on 2026-12-15: banco_datos.Fecha is SQL date.
# Inclusive calendar bounds match a half-open [start, next day) range.
FECHA_COLUMN_TYPE = "date"


@dataclass(frozen=True)
class MetricSpec:
    id: str
    name_es: str
    available: bool
    formula: str | None
    source: str
    notes: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _spec(
    metric_id: str,
    name_es: str,
    formula: str | None,
    source: str,
    notes: str,
    *,
    available: bool = True,
) -> MetricSpec:
    return MetricSpec(
        id=metric_id,
        name_es=name_es,
        available=available,
        formula=formula,
        source=source,
        notes=notes,
    )


METRICS: tuple[MetricSpec, ...] = (
    _spec(
        "ventas_sin_iva",
        "Ventas sin IVA",
        "SUM(TotalSinIva)",
        "banco_datos",
        "Neto comercial. Incluye devoluciones (valores negativos).",
    ),
    _spec(
        "ventas_con_iva",
        "Ventas con IVA",
        "SUM(TotalMasIva)",
        "banco_datos",
        "No usar este total como base de margen.",
    ),
    _spec(
        "iva",
        "IVA",
        "SUM(TotalMasIva - TotalSinIva)",
        "banco_datos",
        "Diferencia de las dos columnas de venta. No es una tarifa fija.",
    ),
    _spec(
        "costo",
        "Costo",
        "SUM(ValorCosto)",
        "banco_datos",
        "Costo de las líneas del mismo filtro que la venta.",
    ),
    _spec(
        "utilidad_bruta",
        "Utilidad bruta",
        "SUM(TotalSinIva) - SUM(ValorCosto)",
        "banco_datos",
        "Sobre venta sin IVA. No resta flete ni gastos contables.",
    ),
    _spec(
        "margen_bruto",
        "Margen bruto",
        "(SUM(TotalSinIva) - SUM(ValorCosto)) / SUM(TotalSinIva)",
        "banco_datos",
        "Denominador cero no produce un margen inventado; el resultado queda indefinido.",
    ),
    _spec(
        "cantidad_neta",
        "Cantidad neta",
        "SUM(Cantidad)",
        "banco_datos",
        "Incluye cantidades negativas de devolución.",
    ),
    _spec(
        "devoluciones",
        "Devoluciones",
        "SUM(TotalSinIva) WHERE Cantidad < 0",
        "banco_datos",
        "No se eliminan del neto salvo que la pregunta lo pida.",
    ),
    _spec(
        "sucursal_fed",
        "Almacén Principal",
        "DocumentosCodigo = 'FED'",
        "banco_datos",
        "La sucursal es el código de documento, no el nombre del cliente.",
    ),
    _spec(
        "sucursal_fet",
        "Calle 5",
        "DocumentosCodigo = 'FET'",
        "banco_datos",
        "Calle 5 / Distribuciones.",
    ),
    _spec(
        "sucursal_fef",
        "Sika Center",
        "DocumentosCodigo = 'FEF'",
        "banco_datos",
        "Bodega física asociada FLO. No filtrar por nombre de cliente.",
    ),
    _spec(
        "exclusiones_documentales",
        "Exclusiones documentales",
        "DocumentosCodigo NOT IN ('XY','AS','TS','YX','ISC')",
        "depotru_kernel.documents",
        "Lista canónica de cinco códigos. No volver a la lista de tres.",
    ),
    _spec(
        "zona_horaria",
        "Zona horaria",
        "America/Bogota",
        "America/Bogota",
        "Fecha es date de negocio. No se aplica un segundo desplazamiento de zona.",
    ),
    _spec(
        "conteo_documentos",
        "Conteo de documentos",
        "COUNT(DISTINCT CONCAT(DocumentosCodigo, ':', NumeroDocumento))",
        "banco_datos",
        "Una factura con varias líneas cuenta una vez. No contar filas.",
    ),
    _spec(
        "ticket_promedio_con_iva",
        "Ticket promedio con IVA",
        "SUM(TotalMasIva) / conteo_documentos",
        "banco_datos",
        "División en decimal. Cero documentos no inventa un ticket.",
    ),
    _spec(
        "ticket_promedio_sin_iva",
        "Ticket promedio sin IVA",
        "SUM(TotalSinIva) / conteo_documentos",
        "banco_datos",
        "Distinto del ticket con IVA.",
    ),
    _spec(
        "clientes_propios_manager",
        "Clientes propios en informe gerencial",
        "Excluir EXCLUDED_CUSTOMERS solo en rankings gerenciales",
        "manager_report.helpers.EXCLUDED_CUSTOMERS",
        "El ranking gerencial excluye la compañía. El total SQL de ventas no aplica ese filtro.",
    ),
    _spec(
        "productos_no_vendibles_manager",
        "Productos no vendibles del informe",
        "Excluir EXCLUDED_PRODUCT_NAMES en el SQL del informe gerencial",
        "manager_report.helpers.EXCLUDED_PRODUCT_NAMES",
        "El informe gerencial excluye esos nombres. Una pregunta NL de ventas no los quita sola.",
    ),
    _spec(
        "almacen_sika",
        "Bodega Sika Center",
        "AlmacenCodigo = 'FLO' cuando la sucursal es FEF",
        "manager_report.helpers.BRANCH_WAREHOUSE_CODES",
        "FED y FET no tienen un código de bodega único en ese mapa.",
    ),
    _spec(
        "stock_web_denylist",
        "Bodegas fuera del stock web",
        "WEBSITE_WAREHOUSE_DENYLIST",
        "website_warehouse_policy",
        "No sumar esas bodegas al disponible del sitio.",
    ),
    _spec(
        "cartera_abierta",
        "Cartera abierta",
        None,
        "J3 via bi.customer_ar_summary",
        "Solo por terceros_id. No hay un total de compañía en este diccionario.",
        available=False,
    ),
    _spec(
        "rotacion_existencias",
        "Rotación de existencias",
        None,
        "reports.rotacion_existencias",
        "Usar el informe de rotación. No se publica una fórmula paralela.",
        available=False,
    ),
    _spec(
        "presupuesto",
        "Presupuesto versus real",
        None,
        "manager_report budget_vs_actual",
        "Si la fuente no responde, el informe marca available=false. No se completa con ventas.",
        available=False,
    ),
    _spec(
        "flete_transporte",
        "Flete y transporte",
        None,
        "transport cost reports",
        "No se resta del margen bruto de ventas.",
        available=False,
    ),
    _spec(
        "vendedor_distinto",
        "Vendedores distintos",
        "COUNT(DISTINCT vendedor_codigo)",
        "banco_datos",
        "Conteo. No se publican nombres de vendedores en el benchmark.",
    ),
)


def metric_by_id(metric_id: str) -> MetricSpec:
    for spec in METRICS:
        if spec.id == metric_id:
            return spec
    raise KeyError(metric_id)


def dictionary_payload() -> dict[str, Any]:
    return {
        "timezone": BUSINESS_TIMEZONE,
        "fecha_column_type": FECHA_COLUMN_TYPE,
        "excluded_document_codes": list(CANONICAL_EXCLUDED_DOCUMENT_CODES),
        "branches": dict(BRANCH_STORES),
        "manager_excluded_customers": sorted(EXCLUDED_CUSTOMERS),
        "manager_excluded_products": list(EXCLUDED_PRODUCT_NAMES),
        "website_warehouse_denylist": sorted(WEBSITE_WAREHOUSE_DENYLIST),
        "metrics": [spec.as_dict() for spec in METRICS],
    }
