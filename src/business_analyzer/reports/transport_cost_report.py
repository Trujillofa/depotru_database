"""Costo real de transporte por cargue (Contabilidad + Nómina J3System).

Toma el resultado del reporte de flete por cargue (hoja ``Por_Cargue``) y le
agrega el costo operativo real de conductores y vehículos según el libro mayor
de J3System:

- Conductor: core mensual = 520506 + 520515 + 520527 (sueldo + horas extras +
  auxilio de transporte) × 1,5 / 30 días.
- Vehículo: costos contables del centro de costo de la placa (combustible,
  peajes, mantenimiento, seguros/SOAT, depreciación, impuesto, viajes/comidas/
  parqueo, cargue/descargue y otros) en el mes, divididos por 30 días, con
  promedio móvil de 12 meses como referencia estándar.
- Cargue: costo del día × días del cargue en modo ``daily``; o absorción del
  100% del costo mensual entre los cargues de la placa en modo ``monthly``.

Solo lectura. Las consultas están parametrizadas con ``%s`` y excluyen los
documentos canónicos de prueba/traslados y los cierres ``CIE``.
"""

from __future__ import annotations

import calendar
import html as html_lib
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from business_analyzer.core.db_factory import get_database
from depotru_kernel.documents import (
    CANONICAL_EXCLUDED_DOCUMENT_CODES,
    excluded_document_sql_in_list,
)
from depotru_kernel.money import format_cop as _format_cop_raw
from depotru_kernel.money import format_pct as _format_pct_raw


def format_pct(value: Any, *, decimals: int = 2) -> str:
    """Porcentaje con dos decimales por convención del reporte."""
    return _format_pct_raw(value, decimals=decimals)


def format_cop(value: Any, *, decimals: int = 0, with_symbol: bool = True) -> str:
    """Monto COP con signo negativo al inicio (``-$1.234``)."""
    if value is None:
        return "-"
    num = float(value)
    prefix = "-" if num < 0 else ""
    return prefix + _format_cop_raw(
        abs(num), decimals=decimals, with_symbol=with_symbol
    )


MONTH_NAMES_ES = (
    "",
    "Enero",
    "Febrero",
    "Marzo",
    "Abril",
    "Mayo",
    "Junio",
    "Julio",
    "Agosto",
    "Septiembre",
    "Octubre",
    "Noviembre",
    "Diciembre",
)

# (clave, etiqueta, códigos PUC). ``otros`` agrupa cualquier clase 5 distinta de
# nómina (5205xx) asignada al centro de costo de la placa.
VEHICLE_COST_CATEGORIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "combustible",
        "Combustible y lubricantes",
        ("529535", "519535"),
    ),
    (
        "peajes",
        "Peajes",
        ("52559501", "51559501", "515595"),
    ),
    (
        "mantenimiento",
        "Mantenimiento y reparaciones",
        ("524540", "514540", "524505"),
    ),
    (
        "seguros_soat",
        "Seguros y SOAT",
        ("523040", "523075", "513040", "513075"),
    ),
    (
        "depreciacion",
        "Depreciación",
        ("526035", "516035"),
    ),
    (
        "impuesto",
        "Impuesto de vehículos",
        ("521540", "511540"),
    ),
    (
        "viajes_comidas_parqueo",
        "Viajes, comidas y parqueo",
        ("529560", "529565", "519565"),
    ),
    (
        "cargue_descargue",
        "Cargue y descargue",
        ("52359501", "51359501"),
    ),
)
CATEGORY_LABELS: dict[str, str] = {
    key: label for key, label, _ in VEHICLE_COST_CATEGORIES
}
CATEGORY_LABELS["otros"] = "Otros costos"
ALL_CATEGORY_KEYS: tuple[str, ...] = tuple(
    [key for key, _, _ in VEHICLE_COST_CATEGORIES] + ["otros"]
)

# Columnas opcionales del reporte de flete que alimenta este reporte.
_FREIGHT_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "cargue": ("cargue", "cargue_id", "despacho", "viaje"),
    "fecha": ("fecha", "fecha_cargue", "fecha_despacho"),
    "vehiculo": ("vehiculo", "placa", "placa_vehiculo"),
    "fisico_kg": ("fisico_kg", "peso_fisico_kg", "peso_fisico"),
    "facturable_kg": (
        "facturable_kg",
        "peso_facturable_kg",
        "peso_facturable",
    ),
    "ventas_netas": ("ventas_netas", "ventas"),
    "utilidad_antes": ("utilidad_antes",),
    "flete_cobrado": ("flete_cobrado",),
    "tarifa_recomendada": ("tarifa_recomendada", "tarifa_rec"),
    "brecha_tarifa": ("brecha_tarifa",),
    "costo_probable": ("costo_probable", "costo_probable_anterior"),
    "hoja_kg": ("hoja_kg",),
    "ts_kg": ("ts_kg",),
    "dias": ("dias", "dias_cargue", "dias_por_cargue"),
}


@dataclass(frozen=True)
class TransportCostConfig:
    """Parámetros del modelo de costo operativo."""

    loading_factor: float = 1.5
    driver_days: int = 30
    trailing_months: int = 12

    def __post_init__(self) -> None:
        if self.loading_factor <= 0:
            raise ValueError("loading_factor debe ser positivo")
        if self.driver_days <= 0:
            raise ValueError("driver_days debe ser positivo")
        if self.trailing_months <= 0:
            raise ValueError("trailing_months debe ser positivo")


@dataclass(frozen=True)
class FreightCargueInput:
    """Fila de la hoja ``Por_Cargue`` del reporte de flete."""

    label: str
    fecha: date
    vehiculo: str
    physical_kg: float
    billable_kg: float
    ventas: float
    utilidad_antes: float
    rent_antes_pct: float
    flete_cobrado: float
    recommended_fee: float
    prior_estimated_cost: float
    sheet_kg: float = 0.0
    ts_kg: float = 0.0
    days: float | None = None


def _norm_token(value: Any) -> str:
    """Mayúsculas sin tildes, alfanumérico y espacios simples."""
    if value is None:
        return ""
    folded = unicodedata.normalize("NFKD", str(value))
    ascii_only = "".join(ch for ch in folded if not unicodedata.combining(ch))
    cleaned = "".join(ch if ch.isalnum() else " " for ch in ascii_only.upper())
    return " ".join(cleaned.split())


def _norm_header(value: Any) -> str:
    if value is None:
        return ""
    folded = unicodedata.normalize("NFKD", str(value))
    ascii_only = "".join(ch for ch in folded if not unicodedata.combining(ch))
    cleaned = "".join(ch.lower() if ch.isalnum() else "_" for ch in ascii_only)
    return "_".join(part for part in cleaned.split("_") if part)


def _as_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("$", "").replace(" ", "")
    if not text:
        return default
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return default


def _parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        raise ValueError("Fecha de cargue vacía en la hoja Por_Cargue")
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text[:19], fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Fecha de cargue inválida: {value!r}")


def _empty_categories() -> dict[str, float]:
    return {key: 0.0 for key in ALL_CATEGORY_KEYS}


def _category_case_sql() -> str:
    parts = ["CASE"]
    for key, _, codes in VEHICLE_COST_CATEGORIES:
        quoted = ", ".join(f"'{code}'" for code in codes)
        parts.append(f"WHEN p.CuentasPucCodigo IN ({quoted}) THEN '{key}'")
    parts.append("ELSE 'otros' END")
    return " ".join(parts)


def _safe_div(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def _fmt_num(value: float | int | None, decimals: int = 0) -> str:
    return format_cop(value, decimals=decimals, with_symbol=False)


def load_freight_cargues(path: str | Path) -> list[FreightCargueInput]:
    """Leer la hoja ``Por_Cargue`` del reporte de flete existente."""
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"No existe el archivo de flete: {source}")
    wb = openpyxl.load_workbook(source, data_only=True, read_only=False)
    try:
        sheet_name = None
        if "Por_Cargue" in wb.sheetnames:
            sheet_name = "Por_Cargue"
        else:
            for name in wb.sheetnames:
                if _norm_header(name) == "por_cargue":
                    sheet_name = name
                    break
        if sheet_name is None:
            raise ValueError(
                "El archivo no contiene la hoja 'Por_Cargue'. "
                "Generelo primero con depotru-freight-analysis --format md,html,xlsx."
            )
        ws = wb[sheet_name]
        rows = [
            [ws.cell(r, c).value for c in range(1, ws.max_column + 1)]
            for r in range(1, ws.max_row + 1)
        ]
    finally:
        wb.close()

    header_idx: int | None = None
    col_map: dict[str, int] = {}
    for idx, row in enumerate(rows[:20]):
        norm_headers = {c: _norm_header(v) for c, v in enumerate(row)}
        found: dict[str, int] = {}
        for field, aliases in _FREIGHT_HEADER_ALIASES.items():
            for c, header in norm_headers.items():
                if header in aliases:
                    found[field] = c
                    break
        if {"cargue", "fecha", "vehiculo", "ventas_netas", "flete_cobrado"} <= set(
            found
        ):
            header_idx = idx
            col_map = found
            break
    if header_idx is None:
        raise ValueError(
            "La hoja Por_Cargue no tiene las columnas esperadas "
            "(Cargue, Fecha, Vehiculo, Ventas_netas, Flete_cobrado)."
        )

    cargues: list[FreightCargueInput] = []
    for row in rows[header_idx + 1 :]:
        if not row:
            continue
        label_raw = row[col_map["cargue"]] if col_map["cargue"] < len(row) else None
        label = str(label_raw or "").strip()
        if not label or label.upper().startswith("TOTAL"):
            continue
        fecha_val = row[col_map["fecha"]] if col_map["fecha"] < len(row) else None
        vehiculo_val = (
            row[col_map["vehiculo"]] if col_map["vehiculo"] < len(row) else None
        )
        vehiculo = str(vehiculo_val or "").strip()
        if not vehiculo:
            continue

        def cell(field: str) -> Any:
            c = col_map.get(field)
            if c is None or c >= len(row):
                return None
            return row[c]

        physical_kg = _as_float(cell("fisico_kg"))
        billable_kg = _as_float(cell("facturable_kg"))
        ventas = _as_float(cell("ventas_netas"))
        utilidad_antes = _as_float(cell("utilidad_antes"))
        rent_antes_pct = _safe_div(utilidad_antes, ventas) * 100.0
        days_raw = cell("dias")
        days_val = _as_float(days_raw, default=0.0)
        cargues.append(
            FreightCargueInput(
                label=label,
                fecha=_parse_date(cell("fecha") or fecha_val),
                vehiculo=vehiculo,
                physical_kg=physical_kg,
                billable_kg=billable_kg,
                ventas=ventas,
                utilidad_antes=utilidad_antes,
                rent_antes_pct=rent_antes_pct,
                flete_cobrado=_as_float(cell("flete_cobrado")),
                recommended_fee=_as_float(cell("tarifa_recomendada")),
                prior_estimated_cost=_as_float(cell("costo_probable")),
                sheet_kg=_as_float(cell("hoja_kg")),
                ts_kg=_as_float(cell("ts_kg")),
                days=days_val if days_val > 0 else None,
            )
        )
    if not cargues:
        raise ValueError("La hoja Por_Cargue no contiene filas de cargue.")
    return cargues


def _resolve_period(cargues: Sequence[FreightCargueInput]) -> dict[str, Any]:
    periods = sorted({(c.fecha.year, c.fecha.month) for c in cargues})
    if len(periods) != 1:
        raise ValueError(
            "Todos los cargues deben pertenecer al mismo mes calendario; "
            f"se encontraron {periods}."
        )
    year, month = periods[0]
    last_day = calendar.monthrange(year, month)[1]
    start = date(year, month, 1)
    end = date(year, month, last_day)
    next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return {
        "year": year,
        "month": month,
        "label": f"{MONTH_NAMES_ES[month]} {year}",
        "start": start,
        "end": end,
        "end_exclusive": next_month,
        "days": last_day,
    }


def _fetch_fleet_centers(db: Any) -> dict[int, str]:
    sql = """
SELECT SubCentroCostoID AS center_id,
       SubCentroCostoNombre AS center_name
FROM AdmSubCentroCosto
WHERE CentroCostoID = 3
ORDER BY SubCentroCostoID
"""
    return {
        int(row["center_id"]): str(row.get("center_name") or "").strip()
        for row in db.execute_query(sql, ())
    }


def _resolve_plate_centers(
    plates: Iterable[str], centers: Mapping[int, str]
) -> dict[str, int]:
    resolved: dict[str, int] = {}
    for plate in sorted(set(plates)):
        norm_plate = _norm_token(plate)
        matches = [
            center_id
            for center_id, name in centers.items()
            if (norm_name := _norm_token(name)) == norm_plate
            or norm_name.startswith(norm_plate + " ")
        ]
        if len(matches) != 1:
            available = ", ".join(sorted(centers.values())) or "(ninguno)"
            raise ValueError(
                f"No se pudo mapear la placa {plate!r} a un único centro de costo "
                f"de flota (coincidencias={len(matches)}). Centros disponibles: "
                f"{available}"
            )
        resolved[plate] = matches[0]
    return resolved


def _fetch_vehicle_costs(
    db: Any,
    start: date,
    end_exclusive: date,
    center_ids: Sequence[int],
) -> dict[int, dict[str, float]]:
    if not center_ids:
        return {}
    excluded_sql = excluded_document_sql_in_list()
    category_case = _category_case_sql()
    center_ph = ", ".join(["%s"] * len(center_ids))
    sql = f"""
SELECT s.SubCentroCostoID AS center_id,
       {category_case} AS category,
       CAST(SUM(CASE WHEN det.MovimientoDetalleTipo = 'D'
                     THEN det.MovimientoDetalleValor
                     ELSE -det.MovimientoDetalleValor END) AS bigint) AS net_cop
FROM ConMovimiento m
JOIN ConMovimientoDetalle det ON det.MovimientoID = m.MovimientoID
JOIN AdmDocumentos dc ON dc.DocumentosID = m.DocumentosID
JOIN AdmCuentasPuc p ON p.CuentasPucID = det.CuentasPucID
JOIN AdmSubCentroCosto s ON s.SubCentroCostoID = det.SubCentroCostoID
WHERE s.CentroCostoID = 3
  AND s.SubCentroCostoID IN ({center_ph})
  AND m.MovimientoFecha >= %s
  AND m.MovimientoFecha < %s
  AND dc.DocumentosCodigo NOT IN ({excluded_sql})
  AND dc.DocumentosCodigo <> 'CIE'
  AND p.CuentasPucCodigo LIKE '5%%'
  AND p.CuentasPucCodigo NOT LIKE '5205%%'
GROUP BY s.SubCentroCostoID, {category_case}
"""
    params = (
        *sorted(set(int(c) for c in center_ids)),
        start.isoformat(),
        end_exclusive.isoformat(),
    )
    out: dict[int, dict[str, float]] = {}
    for row in db.execute_query(sql, params):
        center_id = int(row["center_id"])
        category = str(row["category"])
        if category not in ALL_CATEGORY_KEYS:
            category = "otros"
        bucket = out.setdefault(center_id, _empty_categories())
        bucket[category] += float(row.get("net_cop") or 0.0)
    return out


def _fetch_payroll(
    db: Any,
    start: date,
    end_exclusive: date,
    center_ids: Sequence[int],
) -> tuple[dict[int, dict[str, float]], list[dict[str, Any]]]:
    if not center_ids:
        return {}, []
    sorted_centers = sorted(set(int(c) for c in center_ids))
    params = (
        *sorted_centers,
        start.isoformat(),
        end_exclusive.isoformat(),
    )
    center_ph = ", ".join(["%s"] * len(sorted_centers))
    center_sql = """
SELECT s.SubCentroCostoID AS center_id,
       COUNT(DISTINCT CASE WHEN p.CuentasPucCodigo = '520506'
                            AND det.MovimientoDetalleTipo = 'D'
                            AND t.TercerosEmpleado = 1
                           THEN det.TercerosID END) AS drivers,
       SUM(CASE WHEN p.CuentasPucCodigo = '520506'
                 AND det.MovimientoDetalleTipo = 'D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS sueldo,
       SUM(CASE WHEN p.CuentasPucCodigo = '520515'
                 AND det.MovimientoDetalleTipo = 'D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS horas_extras,
       SUM(CASE WHEN p.CuentasPucCodigo = '520527'
                 AND det.MovimientoDetalleTipo = 'D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS auxilio,
       SUM(CASE WHEN p.CuentasPucCodigo IN ('520506', '520515', '520527')
                 AND det.MovimientoDetalleTipo = 'D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS core,
       SUM(CASE WHEN p.CuentasPucCodigo LIKE '5205%%'
                THEN CASE WHEN det.MovimientoDetalleTipo = 'D'
                          THEN det.MovimientoDetalleValor
                          ELSE -det.MovimientoDetalleValor END
                ELSE 0 END) AS nomina_total
FROM ConMovimiento m
JOIN ConMovimientoDetalle det ON det.MovimientoID = m.MovimientoID
JOIN AdmDocumentos dc ON dc.DocumentosID = m.DocumentosID
JOIN AdmCuentasPuc p ON p.CuentasPucID = det.CuentasPucID
JOIN AdmSubCentroCosto s ON s.SubCentroCostoID = det.SubCentroCostoID
LEFT JOIN AdmTerceros t ON t.TercerosID = det.TercerosID
WHERE dc.DocumentosCodigo = 'NOO'
  AND s.SubCentroCostoID IN ({center_ph})
  AND m.MovimientoFecha >= %s
  AND m.MovimientoFecha < %s
  AND s.CentroCostoID = 3
  AND p.CuentasPucCodigo LIKE '5205%%'
GROUP BY s.SubCentroCostoID
"""
    center_sql = center_sql.format(center_ph=center_ph)
    centers: dict[int, dict[str, float]] = {}
    for row in db.execute_query(center_sql, params):
        centers[int(row["center_id"])] = {
            "drivers": float(row.get("drivers") or 0),
            "sueldo": float(row.get("sueldo") or 0.0),
            "horas_extras": float(row.get("horas_extras") or 0.0),
            "auxilio": float(row.get("auxilio") or 0.0),
            "core": float(row.get("core") or 0.0),
            "nomina_total": float(row.get("nomina_total") or 0.0),
        }

    employee_sql = """
SELECT s.SubCentroCostoID AS center_id,
       det.TercerosID AS employee_id,
       t.TercerosNombres AS employee_name,
       SUM(CASE WHEN p.CuentasPucCodigo = '520506'
                 AND det.MovimientoDetalleTipo = 'D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS sueldo,
       SUM(CASE WHEN p.CuentasPucCodigo = '520515'
                 AND det.MovimientoDetalleTipo = 'D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS horas_extras,
       SUM(CASE WHEN p.CuentasPucCodigo = '520527'
                 AND det.MovimientoDetalleTipo = 'D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS auxilio,
       SUM(CASE WHEN p.CuentasPucCodigo IN ('520506', '520515', '520527')
                 AND det.MovimientoDetalleTipo = 'D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS core,
       SUM(CASE WHEN det.MovimientoDetalleTipo = 'D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS devengado_total
FROM ConMovimiento m
JOIN ConMovimientoDetalle det ON det.MovimientoID = m.MovimientoID
JOIN AdmDocumentos dc ON dc.DocumentosID = m.DocumentosID
JOIN AdmCuentasPuc p ON p.CuentasPucID = det.CuentasPucID
JOIN AdmSubCentroCosto s ON s.SubCentroCostoID = det.SubCentroCostoID
JOIN AdmTerceros t ON t.TercerosID = det.TercerosID
WHERE dc.DocumentosCodigo = 'NOO'
  AND s.SubCentroCostoID IN ({center_ph})
  AND m.MovimientoFecha >= %s
  AND m.MovimientoFecha < %s
  AND s.CentroCostoID = 3
  AND p.CuentasPucCodigo LIKE '5205%%'
  AND t.TercerosEmpleado = 1
GROUP BY s.SubCentroCostoID, det.TercerosID, t.TercerosNombres
ORDER BY s.SubCentroCostoID, t.TercerosNombres
"""
    employee_sql = employee_sql.format(center_ph=center_ph)
    employees: list[dict[str, Any]] = []
    for row in db.execute_query(employee_sql, params):
        employees.append(
            {
                "center_id": int(row["center_id"]),
                "employee_id": int(row["employee_id"]),
                "employee_name": str(row.get("employee_name") or "").strip(),
                "sueldo": float(row.get("sueldo") or 0.0),
                "horas_extras": float(row.get("horas_extras") or 0.0),
                "auxilio": float(row.get("auxilio") or 0.0),
                "core": float(row.get("core") or 0.0),
                "devengado_total": float(row.get("devengado_total") or 0.0),
            }
        )
    return centers, employees


def _shift_month_start(year: int, month: int, delta_months: int) -> date:
    total = year * 12 + (month - 1) + delta_months
    y, m0 = divmod(total, 12)
    return date(y, m0 + 1, 1)


def _build_plate_metrics(
    *,
    plate_map: Mapping[str, int],
    centers: Mapping[int, str],
    vehicle_month: Mapping[int, Mapping[str, float]],
    vehicle_12m: Mapping[int, Mapping[str, float]],
    payroll_centers: Mapping[int, Mapping[str, float]],
    config: TransportCostConfig,
    days_months: int,
) -> dict[str, dict[str, Any]]:
    metrics: dict[str, dict[str, Any]] = {}
    for plate, center_id in plate_map.items():
        pay = payroll_centers.get(center_id, {})
        core = float(pay.get("core") or 0.0)
        standard_monthly = core * config.loading_factor
        standard_daily = standard_monthly / config.driver_days
        actual_monthly = float(pay.get("nomina_total") or 0.0)

        month_cats = _empty_categories()
        for key, value in (vehicle_month.get(center_id) or {}).items():
            if key in month_cats:
                month_cats[key] += float(value or 0.0)
        twelve_cats = _empty_categories()
        for key, value in (vehicle_12m.get(center_id) or {}).items():
            if key in twelve_cats:
                twelve_cats[key] += float(value or 0.0)

        vehicle_month_total = sum(month_cats.values())
        vehicle_12m_total = sum(twelve_cats.values())
        vehicle_12m_avg_month = vehicle_12m_total / config.trailing_months
        metrics[plate] = {
            "vehiculo": plate,
            "center_id": center_id,
            "center_name": centers.get(center_id, ""),
            "drivers": int(round(float(pay.get("drivers") or 0.0))),
            "driver_sueldo": float(pay.get("sueldo") or 0.0),
            "driver_horas_extras": float(pay.get("horas_extras") or 0.0),
            "driver_auxilio": float(pay.get("auxilio") or 0.0),
            "driver_core_monthly": core,
            "driver_standard_monthly": standard_monthly,
            "driver_standard_daily": standard_daily,
            "driver_actual_monthly": actual_monthly,
            "driver_actual_daily": actual_monthly / config.driver_days,
            "driver_actual_loading_ratio": _safe_div(actual_monthly, core),
            "vehicle_monthly_categories": month_cats,
            "vehicle_monthly_total": vehicle_month_total,
            "vehicle_daily_actual": vehicle_month_total / days_months,
            "vehicle_12m_categories": twelve_cats,
            "vehicle_12m_total": vehicle_12m_total,
            "vehicle_12m_monthly_avg": vehicle_12m_avg_month,
            "vehicle_12m_daily": vehicle_12m_avg_month / days_months,
            "vehicle_other_total": (
                month_cats["viajes_comidas_parqueo"]
                + month_cats["cargue_descargue"]
                + month_cats["depreciacion"]
                + month_cats["impuesto"]
                + month_cats["otros"]
            ),
        }
    return metrics


def run_transport_cost_report(
    freight_xlsx: str | Path,
    *,
    db_j3: Any | None = None,
    days_per_cargue: float = 1.0,
    allocation_mode: str = "daily",
    config: TransportCostConfig | None = None,
) -> dict[str, Any]:
    """Construir el reporte de costo operativo real a partir de ``Por_Cargue``."""
    if allocation_mode not in {"daily", "monthly"}:
        raise ValueError("allocation_mode debe ser 'daily' o 'monthly'")
    if days_per_cargue <= 0:
        raise ValueError("days_per_cargue debe ser positivo")
    cfg = config or TransportCostConfig()
    cargues = load_freight_cargues(freight_xlsx)
    period = _resolve_period(cargues)
    start: date = period["start"]
    end_exclusive: date = period["end_exclusive"]
    days_months = int(period["days"])

    j3 = db_j3 or get_database("J3System")
    centers = _fetch_fleet_centers(j3)
    plate_map = _resolve_plate_centers([c.vehiculo for c in cargues], centers)
    target_centers = sorted(set(plate_map.values()))

    vehicle_month = _fetch_vehicle_costs(j3, start, end_exclusive, target_centers)
    start_12m = _shift_month_start(
        period["year"], period["month"], -(cfg.trailing_months - 1)
    )
    vehicle_12m = _fetch_vehicle_costs(j3, start_12m, end_exclusive, target_centers)
    payroll_centers, employees = _fetch_payroll(
        j3, start, end_exclusive, target_centers
    )

    plate_metrics = _build_plate_metrics(
        plate_map=plate_map,
        centers=centers,
        vehicle_month=vehicle_month,
        vehicle_12m=vehicle_12m,
        payroll_centers=payroll_centers,
        config=cfg,
        days_months=days_months,
    )

    warnings: list[str] = []
    used_default_days = False
    plate_days_total: dict[str, float] = defaultdict(float)
    cargue_days: list[float] = []
    for item in cargues:
        row_days = item.days if item.days is not None else None
        if row_days is None:
            used_default_days = True
            row_days = float(days_per_cargue)
        cargue_days.append(float(row_days))
        plate_days_total[item.vehiculo] += float(row_days)
    if used_default_days:
        warnings.append(
            "El archivo no trae dias por cargue (o faltan en algunas filas); "
            f"se usaron {days_per_cargue:g} dia(s) por defecto."
        )

    for plate, m in plate_metrics.items():
        if m["drivers"] == 0 or m["driver_core_monthly"] == 0:
            warnings.append(
                f"Placa {plate}: sin registros de nomina NOO con sueldo en {period['label']}; "
                "el costo del conductor queda en $0. Revisar asignacion de centros de costo."
            )
        if m["vehicle_monthly_total"] == 0:
            warnings.append(
                f"Placa {plate}: sin costos contables de vehiculo en {period['label']}; "
                "el costo del vehiculo queda en $0."
            )
        if abs(m["driver_actual_monthly"]) < 0.01 and m["driver_core_monthly"] > 0:
            warnings.append(
                f"Placa {plate}: tiene sueldo pero la nomina total 5205xx es $0; revisar documento NOO."
            )

    by_cargue: list[dict[str, Any]] = []
    for item, row_days in zip(cargues, cargue_days):
        m = plate_metrics[item.vehiculo]
        if allocation_mode == "monthly":
            share = _safe_div(row_days, plate_days_total[item.vehiculo])
            driver_cost = m["driver_standard_monthly"] * share
            vehicle_cost = m["vehicle_monthly_total"] * share
            vehicle_cost_12m = m["vehicle_12m_monthly_avg"] * share
        else:
            driver_cost = m["driver_standard_daily"] * row_days
            vehicle_cost = m["vehicle_daily_actual"] * row_days
            vehicle_cost_12m = m["vehicle_12m_daily"] * row_days
        total_cost = driver_cost + vehicle_cost
        total_cost_12m = driver_cost + vehicle_cost_12m
        utilidad_antes = item.utilidad_antes
        ventas = item.ventas
        flete = item.flete_cobrado
        tons_billable = item.billable_kg / 1000.0
        by_cargue.append(
            {
                "cargue": item.label,
                "fecha": item.fecha.isoformat(),
                "vehiculo": item.vehiculo,
                "center_id": m["center_id"],
                "dias": float(row_days),
                "sheet_kg": item.sheet_kg,
                "ts_kg": item.ts_kg,
                "physical_kg": item.physical_kg,
                "billable_kg": item.billable_kg,
                "ventas": ventas,
                "utilidad_antes": utilidad_antes,
                "rent_antes_pct": _safe_div(utilidad_antes, ventas) * 100.0,
                "flete_cobrado": flete,
                "recommended_fee": item.recommended_fee,
                "prior_estimated_cost": item.prior_estimated_cost,
                "driver_core_monthly": m["driver_core_monthly"],
                "driver_standard_monthly": m["driver_standard_monthly"],
                "driver_standard_daily": m["driver_standard_daily"],
                "driver_actual_monthly": m["driver_actual_monthly"],
                "driver_actual_daily": m["driver_actual_daily"],
                "driver_cost_allocated": driver_cost,
                "vehicle_monthly_actual": m["vehicle_monthly_total"],
                "vehicle_daily_actual": m["vehicle_daily_actual"],
                "vehicle_cost_allocated": vehicle_cost,
                "vehicle_12m_daily": m["vehicle_12m_daily"],
                "vehicle_cost_allocated_12m": vehicle_cost_12m,
                "total_cost_real": total_cost,
                "total_cost_12m": total_cost_12m,
                "utilidad_despues_real": utilidad_antes - total_cost,
                "rent_despues_real_pct": _safe_div(utilidad_antes - total_cost, ventas)
                * 100.0,
                "cobertura_real_pct": _safe_div(flete, total_cost) * 100.0,
                "brecha_flete_real": flete - total_cost,
                "tarifa_equilibrio_real_cop_t": _safe_div(total_cost, tons_billable),
                "utilidad_despues_12m": utilidad_antes - total_cost_12m,
                "rent_despues_12m_pct": _safe_div(
                    utilidad_antes - total_cost_12m, ventas
                )
                * 100.0,
                "cobertura_12m_pct": _safe_div(flete, total_cost_12m) * 100.0,
                "brecha_flete_12m": flete - total_cost_12m,
                "tarifa_equilibrio_12m_cop_t": _safe_div(total_cost_12m, tons_billable),
                "delta_vs_prior_estimated": total_cost - item.prior_estimated_cost,
                "driver_cost_pct": _safe_div(driver_cost, total_cost) * 100.0,
                "vehicle_cost_pct": _safe_div(vehicle_cost, total_cost) * 100.0,
            }
        )

    # Resumen por placa (únicos centros de costo) y conductores.
    by_plate: list[dict[str, Any]] = []
    for plate in sorted(plate_metrics):
        m = plate_metrics[plate]
        rows = [r for r in by_cargue if r["vehiculo"] == plate]
        assigned_real = sum(r["total_cost_real"] for r in rows)
        assigned_12m = sum(r["total_cost_12m"] for r in rows)
        driver_assigned = sum(r["driver_cost_allocated"] for r in rows)
        vehicle_assigned = sum(r["vehicle_cost_allocated"] for r in rows)
        vehicle_12m_assigned = sum(r["vehicle_cost_allocated_12m"] for r in rows)
        monthly_cost_real = m["driver_standard_monthly"] + m["vehicle_monthly_total"]
        monthly_cost_12m = m["driver_standard_monthly"] + m["vehicle_12m_monthly_avg"]
        by_plate.append(
            {
                **m,
                "cargues_count": len(rows),
                "days_in_report": sum(r["dias"] for r in rows),
                "assigned_driver_cost": driver_assigned,
                "assigned_vehicle_cost": vehicle_assigned,
                "assigned_vehicle_cost_12m": vehicle_12m_assigned,
                "assigned_cost_real": assigned_real,
                "assigned_cost_12m": assigned_12m,
                "monthly_cost_real": monthly_cost_real,
                "monthly_cost_12m": monthly_cost_12m,
                "monthly_absorption_real_pct": _safe_div(
                    assigned_real, monthly_cost_real
                )
                * 100.0,
                "monthly_absorption_12m_pct": _safe_div(assigned_12m, monthly_cost_12m)
                * 100.0,
            }
        )

    plate_to_driver_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    center_to_plate = {cid: plate for plate, cid in plate_map.items()}
    for emp in employees:
        plate = center_to_plate.get(emp["center_id"])
        if plate is None:
            continue
        standard_monthly = emp["core"] * cfg.loading_factor
        plate_to_driver_rows[plate].append(
            {
                "vehiculo": plate,
                "center_id": emp["center_id"],
                "employee_id": emp["employee_id"],
                "employee_name": emp["employee_name"],
                "sueldo": emp["sueldo"],
                "horas_extras": emp["horas_extras"],
                "auxilio": emp["auxilio"],
                "core": emp["core"],
                "standard_monthly": standard_monthly,
                "standard_daily": standard_monthly / cfg.driver_days,
                "devengado_total": emp["devengado_total"],
            }
        )
    drivers = sorted(
        [r for rows in plate_to_driver_rows.values() for r in rows],
        key=lambda r: (r["vehiculo"], r["employee_name"]),
    )

    # Totales del portafolio.
    total_ventas = sum(r["ventas"] for r in by_cargue)
    total_util_before = sum(r["utilidad_antes"] for r in by_cargue)
    total_flete = sum(r["flete_cobrado"] for r in by_cargue)
    total_prior_est = sum(r["prior_estimated_cost"] for r in by_cargue)
    total_billable_kg = sum(r["billable_kg"] for r in by_cargue)
    total_driver_core_month = sum(p["driver_core_monthly"] for p in by_plate)
    total_driver_std_month = sum(p["driver_standard_monthly"] for p in by_plate)
    total_driver_actual_month = sum(p["driver_actual_monthly"] for p in by_plate)
    total_driver_std_day = sum(p["driver_standard_daily"] for p in by_plate)
    total_vehicle_month = sum(p["vehicle_monthly_total"] for p in by_plate)
    total_vehicle_day = sum(p["vehicle_daily_actual"] for p in by_plate)
    total_vehicle_12m_avg_month = sum(p["vehicle_12m_monthly_avg"] for p in by_plate)
    total_vehicle_12m_day = sum(p["vehicle_12m_daily"] for p in by_plate)
    monthly_cost_real_total = sum(p["monthly_cost_real"] for p in by_plate)
    monthly_cost_12m_total = sum(p["monthly_cost_12m"] for p in by_plate)
    total_cost_real = sum(r["total_cost_real"] for r in by_cargue)
    total_cost_12m = sum(r["total_cost_12m"] for r in by_cargue)
    total_driver_alloc = sum(r["driver_cost_allocated"] for r in by_cargue)
    total_vehicle_alloc = sum(r["vehicle_cost_allocated"] for r in by_cargue)
    total_vehicle_alloc_12m = sum(r["vehicle_cost_allocated_12m"] for r in by_cargue)
    util_after_real = total_util_before - total_cost_real
    util_after_12m = total_util_before - total_cost_12m
    summary = {
        "cargues_count": len(by_cargue),
        "plates_count": len(by_plate),
        "total_days": sum(cargue_days),
        "ventas": total_ventas,
        "utilidad_antes": total_util_before,
        "rent_antes_pct": _safe_div(total_util_before, total_ventas) * 100.0,
        "flete_cobrado": total_flete,
        "prior_estimated_cost": total_prior_est,
        "total_billable_kg": total_billable_kg,
        "driver_core_monthly_total": total_driver_core_month,
        "driver_standard_monthly_total": total_driver_std_month,
        "driver_standard_daily_total": total_driver_std_day,
        "driver_actual_monthly_total": total_driver_actual_month,
        "driver_actual_daily_total": (total_driver_actual_month / cfg.driver_days),
        "driver_actual_loading_ratio": _safe_div(
            total_driver_actual_month, total_driver_core_month
        ),
        "vehicle_monthly_total": total_vehicle_month,
        "vehicle_daily_total": total_vehicle_day,
        "vehicle_12m_monthly_avg_total": total_vehicle_12m_avg_month,
        "vehicle_12m_daily_total": total_vehicle_12m_day,
        "monthly_cost_real_total": monthly_cost_real_total,
        "monthly_cost_12m_total": monthly_cost_12m_total,
        "total_driver_cost_allocated": total_driver_alloc,
        "total_vehicle_cost_allocated": total_vehicle_alloc,
        "total_vehicle_cost_allocated_12m": total_vehicle_alloc_12m,
        "total_cost_real": total_cost_real,
        "total_cost_12m": total_cost_12m,
        "utilidad_despues_real": util_after_real,
        "rent_despues_real_pct": _safe_div(util_after_real, total_ventas) * 100.0,
        "cobertura_real_pct": _safe_div(total_flete, total_cost_real) * 100.0,
        "brecha_flete_real": total_flete - total_cost_real,
        "utilidad_despues_12m": util_after_12m,
        "rent_despues_12m_pct": _safe_div(util_after_12m, total_ventas) * 100.0,
        "cobertura_12m_pct": _safe_div(total_flete, total_cost_12m) * 100.0,
        "brecha_flete_12m": total_flete - total_cost_12m,
        "monthly_absorption_real_pct": _safe_div(
            total_cost_real, monthly_cost_real_total
        )
        * 100.0,
        "monthly_absorption_12m_pct": _safe_div(total_cost_12m, monthly_cost_12m_total)
        * 100.0,
        "full_month_cost_real": monthly_cost_real_total,
        "full_month_cost_12m": monthly_cost_12m_total,
        "full_month_utilidad_despues_real": (
            total_util_before - monthly_cost_real_total
        ),
        "full_month_rent_despues_real_pct": _safe_div(
            total_util_before - monthly_cost_real_total, total_ventas
        )
        * 100.0,
        "full_month_cobertura_real_pct": _safe_div(total_flete, monthly_cost_real_total)
        * 100.0,
        "full_month_utilidad_despues_12m": (total_util_before - monthly_cost_12m_total),
        "full_month_rent_despues_12m_pct": _safe_div(
            total_util_before - monthly_cost_12m_total, total_ventas
        )
        * 100.0,
        "full_month_cobertura_12m_pct": _safe_div(total_flete, monthly_cost_12m_total)
        * 100.0,
        "tarifa_equilibrio_real_cop_t": _safe_div(
            total_cost_real, total_billable_kg / 1000.0
        ),
        "tarifa_equilibrio_12m_cop_t": _safe_div(
            total_cost_12m, total_billable_kg / 1000.0
        ),
        "delta_vs_prior_estimated": total_cost_real - total_prior_est,
    }

    if allocation_mode == "daily" and summary["monthly_absorption_real_pct"] < 99.0:
        warnings.append(
            "Asignacion diaria: los cargues del archivo absorben solo "
            f"{format_pct(summary['monthly_absorption_real_pct'])} "
            f"({format_cop(total_cost_real)} de {format_cop(monthly_cost_real_total)}) "
            "del costo mensual de las placas reportadas. Si el archivo contiene "
            "todos los viajes del mes, use --allocation-mode monthly o indique "
            "los dias reales por cargue. Bajo absorcion mensual completa, la "
            f"utilidad despues de transporte seria "
            f"{format_cop(summary['full_month_utilidad_despues_real'])} "
            f"({format_pct(summary['full_month_rent_despues_real_pct'])}) y el flete "
            f"cubriria {format_pct(summary['full_month_cobertura_real_pct'])}."
        )

    vehicle_mix: dict[str, float] = {
        key: sum(p["vehicle_monthly_categories"][key] for p in by_plate)
        for key in ALL_CATEGORY_KEYS
    }
    top_vehicle_key = (
        max(vehicle_mix, key=lambda k: vehicle_mix[k]) if vehicle_mix else "otros"
    )
    summary["vehicle_cost_mix"] = vehicle_mix
    summary["vehicle_top_category"] = top_vehicle_key
    summary["vehicle_top_category_label"] = CATEGORY_LABELS[top_vehicle_key]
    summary["vehicle_top_category_share_pct"] = (
        _safe_div(vehicle_mix[top_vehicle_key], total_vehicle_month) * 100.0
    )
    summary["driver_top_vehicle"] = (
        max(by_plate, key=lambda p: p["driver_standard_daily"])["vehiculo"]
        if by_plate
        else ""
    )

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    inputs_required = [
        "Facturas despachadas por cargue (factura, fecha, placa, kilos): alimentan ventas netas, utilidad antes de transporte y flete cobrado. En este reporte se tomaron de la hoja Por_Cargue del archivo de flete.",
        "Dias reales por cargue/viaje (columna opcional Dias en Por_Cargue o --days-per-cargue). Si no se informa, el reporte asume 1.0 dia por cargue.",
        "Nomina mensual J3System documento NOO: sueldo (520506), horas extras (520515) y auxilio de transporte (520527) por conductor y por centro de costo. El reporte usa el valor monetario de horas extras ya contabilizado y aplica el factor 1.5 al core.",
        "Contabilidad J3System por placa/centro de costo: combustible y lubricantes, peajes, mantenimiento, seguros/SOAT, depreciacion, impuesto de vehiculos, viajes/comidas/parqueo, cargue/descargue y otros costos de clase 5.",
        "Mapeo placa -> centro de costo (AdmSubCentroCosto, CentroCostoID=3). Si entra una placa nueva sin centro equivalente, el reporte falla cerrado y pide normalizar el maestro.",
        "Regla de asignacion: modo daily (costo mensual / 30 x dias del cargue) o modo monthly (absorber 100% del costo mensual entre los cargues de esa placa en el archivo).",
        "Opcional para siguiente fase: permisos SELECT sobre Nom* (horas reales de extras/novedades) y Veh* (master de vehiculos/conductores); con el login BI actual esas tablas responden permiso denegado (error 229).",
    ]

    return {
        "meta": {
            "title": (
                "Costo operativo real de transporte por cargue — "
                f"{Path(freight_xlsx).stem}"
            ),
            "generated_at": generated_at,
            "source_workbook": str(Path(freight_xlsx)),
            "source_sheet": "Por_Cargue",
            "database": "J3System",
            "excluded_codes": list(CANONICAL_EXCLUDED_DOCUMENT_CODES) + ["CIE"],
            "period": {
                "year": period["year"],
                "month": period["month"],
                "label": period["label"],
                "start": start.isoformat(),
                "end": period["end"].isoformat(),
                "days": days_months,
            },
            "allocation_mode": allocation_mode,
            "days_per_cargue_default": float(days_per_cargue),
            "loading_factor": cfg.loading_factor,
            "driver_days": cfg.driver_days,
            "trailing_months": cfg.trailing_months,
            "days_in_month_for_vehicle": days_months,
        },
        "summary": summary,
        "by_cargue": by_cargue,
        "by_plate": by_plate,
        "drivers": drivers,
        "warnings": warnings,
        "inputs_required": inputs_required,
    }


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    out = [
        "| " + " | ".join(headers) + " |",
        "|" + "|".join("---" for _ in headers) + "|",
    ]
    for row in rows:
        out.append("| " + " | ".join(row) + " |")
    return out


def render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    meta = report["meta"]
    period = meta["period"]
    by_plate = report["by_plate"]
    by_cargue = report["by_cargue"]
    drivers = report["drivers"]
    lines: list[str] = [
        f"# {meta['title']}",
        "",
        f"**Fecha de generacion:** {meta['generated_at']}  ",
        (
            f"**Fuente:** `{Path(meta['source_workbook']).name}` "
            f"(hoja `{meta['source_sheet']}`) + `J3System` Contabilidad y Nomina "
            f"(exclusiones: `{', '.join(meta['excluded_codes'])}`).  "
        ),
        f"**Periodo contable:** {period['start']} a {period['end']} ({period['label']}); "
        f"**modo de asignacion:** `{meta['allocation_mode']}`; "
        f"**factor conductor:** {meta['loading_factor']:g}x; "
        f"**dias por cargue por defecto:** {meta['days_per_cargue_default']:g}.",
        "",
        "---",
        "",
        "## 1. Resumen ejecutivo",
        "",
        f"- **Cargues:** {s['cargues_count']} cargues de {s['plates_count']} placas "
        f"({_fmt_num(s['total_days'], 1)} dias asignados).",
        f"- **Ventas y margen antes de transporte:** ventas netas {format_cop(s['ventas'])}; "
        f"utilidad antes {format_cop(s['utilidad_antes'])} ({format_pct(s['rent_antes_pct'])}); "
        f"flete cobrado {format_cop(s['flete_cobrado'])}.",
        f"- **Nomina estandar (core x {meta['loading_factor']:g}):** core mensual "
        f"{format_cop(s['driver_core_monthly_total'])}; mensual estandar "
        f"{format_cop(s['driver_standard_monthly_total'])}; diario "
        f"{format_cop(s['driver_standard_daily_total'])}; nomina real NOO del mes "
        f"{format_cop(s['driver_actual_monthly_total'])} (ratio real "
        f"{_fmt_num(s['driver_actual_loading_ratio'], 3)}x).",
        f"- **Vehiculos de las placas reportadas:** costo contable real del mes "
        f"{format_cop(s['vehicle_monthly_total'])}; costo diario real "
        f"{format_cop(s['vehicle_daily_total'])}; promedio movil 12m diario "
        f"{format_cop(s['vehicle_12m_daily_total'])} (mensual promedio "
        f"{format_cop(s['vehicle_12m_monthly_avg_total'])}).",
        f"- **Costo asignado a los cargues:** {format_cop(s['total_cost_real'])} con "
        f"vehiculo real del mes; {format_cop(s['total_cost_12m'])} con vehiculo "
        f"promedio 12m. Conductor estandar asignado: "
        f"{format_cop(s['total_driver_cost_allocated'])}; vehiculo asignado: "
        f"{format_cop(s['total_vehicle_cost_allocated'])}.",
        f"- **Cobertura con flete cobrado:** "
        f"{format_pct(s['cobertura_real_pct'])} (real mes) / "
        f"{format_pct(s['cobertura_12m_pct'])} (12m); brecha "
        f"{format_cop(s['brecha_flete_real'])} / {format_cop(s['brecha_flete_12m'])}.",
        f"- **Utilidad despues de transporte:** {format_cop(s['utilidad_despues_real'])} "
        f"({format_pct(s['rent_despues_real_pct'])}) real mes; "
        f"{format_cop(s['utilidad_despues_12m'])} ({format_pct(s['rent_despues_12m_pct'])}) "
        f"base 12m.",
        f"- **Absorcion del costo mensual:** los cargues del archivo absorben "
        f"{format_pct(s['monthly_absorption_real_pct'])} del costo mensual estimado "
        f"de esas placas ({format_cop(s['monthly_cost_real_total'])} / mes). "
        "Si estos cargues fueran toda la operacion de las placas, la utilidad "
        f"despues de transporte seria {format_cop(s['full_month_utilidad_despues_real'])} "
        f"({format_pct(s['full_month_rent_despues_real_pct'])}) y el flete cubriria "
        f"{format_pct(s['full_month_cobertura_real_pct'])}. Ver alerta en la seccion 7.",
        "",
        "---",
        "",
        "## 2. Entradas necesarias ademas de facturas",
        "",
        "El calculo usa estas entradas; las que no vienen en el archivo de flete se "
        "consultan automaticamente de J3System:",
        "",
    ]
    for item in report["inputs_required"]:
        lines.append(f"- {item}")
    lines.extend(
        [
            "",
            "---",
            "",
            "## 3. Formula aplicada",
            "",
            "```text",
            "driver_core_mensual   = 520506 SUELDOS + 520515 HORAS EXTRAS + 520527 AUXILIO TRANSPORTE",
            "driver_mensual_est    = driver_core_mensual x 1.5",
            "driver_dia_est        = driver_mensual_est / 30",
            "vehicle_mes_real      = suma cuentas clase 5 del centro de costo (sin 5205xx)",
            "vehicle_dia_real      = vehicle_mes_real / dias_del_mes",
            "vehicle_12m_dia       = (vehicle_12m_total / 12) / dias_del_mes",
            "costo_cargue_daily    = (driver_dia_est + vehicle_dia_real) x dias_cargue",
            "costo_cargue_12m      = (driver_dia_est + vehicle_12m_dia) x dias_cargue",
            "costo_cargue_monthly  = (driver_mensual_est + vehicle_mes_real) x (dias_cargue / dias_placa_en_archivo)",
            "utilidad_despues      = utilidad_antes - costo_cargue",
            "cobertura             = flete_cobrado / costo_cargue",
            "```",
            "",
            "Cuentas de vehiculo incluidas: combustible/lubricantes, peajes, mantenimiento, "
            "seguros/SOAT, depreciacion, impuesto de vehiculos, viajes/comidas/parqueo, "
            "cargue/descargue y otros de clase 5 asignados por `AdmSubCentroCosto`. "
            "El signo economico es `D - C` (creditos/reversos reducen el costo).",
            "",
            "---",
            "",
            "## 4. Nomina por placa (mensual)",
            "",
        ]
    )
    lines.extend(
        _table(
            [
                "Placa",
                "Conductores",
                "Sueldo",
                "Horas extra",
                "Auxilio",
                "Core",
                "x1.5 mensual",
                "x1.5 diario",
                "Nomina real",
                "Ratio real",
            ],
            [
                [
                    p["vehiculo"],
                    str(p["drivers"]),
                    format_cop(p["driver_sueldo"]),
                    format_cop(p["driver_horas_extras"]),
                    format_cop(p["driver_auxilio"]),
                    format_cop(p["driver_core_monthly"]),
                    format_cop(p["driver_standard_monthly"]),
                    format_cop(p["driver_standard_daily"]),
                    format_cop(p["driver_actual_monthly"]),
                    _fmt_num(p["driver_actual_loading_ratio"], 3),
                ]
                for p in by_plate
            ],
        )
    )
    lines.extend(
        [
            "",
            "### Conductores individuales",
            "",
        ]
    )
    if drivers:
        lines.extend(
            _table(
                [
                    "Placa",
                    "Conductor",
                    "Sueldo",
                    "Horas extra",
                    "Auxilio",
                    "Core",
                    "x1.5 mensual",
                    "x1.5 diario",
                    "Devengado total",
                ],
                [
                    [
                        d["vehiculo"],
                        d["employee_name"],
                        format_cop(d["sueldo"]),
                        format_cop(d["horas_extras"]),
                        format_cop(d["auxilio"]),
                        format_cop(d["core"]),
                        format_cop(d["standard_monthly"]),
                        format_cop(d["standard_daily"]),
                        format_cop(d["devengado_total"]),
                    ]
                    for d in drivers
                ],
            )
        )
    else:
        lines.append(
            "_No se encontraron conductores con nomina en los centros de costo._"
        )
    lines.extend(
        [
            "",
            "---",
            "",
            "## 5. Costos de vehiculo por placa",
            "",
        ]
    )
    lines.extend(
        _table(
            [
                "Placa",
                "Combustible",
                "Peajes",
                "Mantenimiento",
                "Seguros/SOAT",
                "Otros*",
                "Total mes",
                "Dia real mes",
                "Dia promedio 12m",
                "Cargues archivo",
                "Absorcion mes",
            ],
            [
                [
                    p["vehiculo"],
                    format_cop(p["vehicle_monthly_categories"]["combustible"]),
                    format_cop(p["vehicle_monthly_categories"]["peajes"]),
                    format_cop(p["vehicle_monthly_categories"]["mantenimiento"]),
                    format_cop(p["vehicle_monthly_categories"]["seguros_soat"]),
                    format_cop(p["vehicle_other_total"]),
                    format_cop(p["vehicle_monthly_total"]),
                    format_cop(p["vehicle_daily_actual"]),
                    format_cop(p["vehicle_12m_daily"]),
                    str(p["cargues_count"]),
                    format_pct(p["monthly_absorption_real_pct"]),
                ]
                for p in by_plate
            ],
        )
    )
    lines.extend(
        [
            "",
            "*Otros = viajes/comidas/parqueo + cargue/descargue + depreciacion + impuesto + otros. "
            "El detalle completo por categoria esta en la hoja `Por_Vehiculo` del Excel.",
            "",
            "---",
            "",
            "## 6. Resultado por cargue",
            "",
        ]
    )
    lines.extend(
        _table(
            [
                "Cargue",
                "Vehiculo",
                "Dias",
                "Ventas netas",
                "Util. antes (rent.)",
                "Flete cobrado",
                "Costo real mes",
                "Util. despues (rent.)",
                "Cubre real",
                "Costo 12m",
                "Cubre 12m",
            ],
            [
                [
                    r["cargue"],
                    r["vehiculo"],
                    _fmt_num(r["dias"], 1),
                    format_cop(r["ventas"]),
                    f"{format_cop(r['utilidad_antes'])} ({format_pct(r['rent_antes_pct'])})",
                    format_cop(r["flete_cobrado"]),
                    format_cop(r["total_cost_real"]),
                    f"{format_cop(r['utilidad_despues_real'])} ({format_pct(r['rent_despues_real_pct'])})",
                    format_pct(r["cobertura_real_pct"]),
                    format_cop(r["total_cost_12m"]),
                    format_pct(r["cobertura_12m_pct"]),
                ]
                for r in by_cargue
            ],
        )
    )
    lines.extend(
        [
            "",
            f"**Total cargues:** costo real mes {format_cop(s['total_cost_real'])}; "
            f"costo base 12m {format_cop(s['total_cost_12m'])}; "
            f"costo probable anterior (referencia externa del reporte de flete) "
            f"{format_cop(s['prior_estimated_cost'])}; diferencia "
            f"{format_cop(s['delta_vs_prior_estimated'])}.",
            "",
            "---",
            "",
            "## 7. Hallazgos y alertas",
            "",
            f"- El factor 1.5 sobre el core de nomina da un costo mensual estandar de "
            f"{format_cop(s['driver_standard_monthly_total'])} frente a una nomina real "
            f"NOO de {format_cop(s['driver_actual_monthly_total'])} "
            f"(ratio real {_fmt_num(s['driver_actual_loading_ratio'], 3)}x).",
            f"- El mayor componente de costo de vehiculo en el mes es "
            f"**{s['vehicle_top_category_label']}** con "
            f"{format_pct(s['vehicle_top_category_share_pct'])} del total "
            f"({format_cop(s['vehicle_cost_mix'][s['vehicle_top_category']])}).",
            f"- El vehiculo con mayor costo diario de conductor es "
            f"**{s['driver_top_vehicle']}**.",
            "- El costo del vehiculo real del mes puede tener picos por mantenimiento, "
            "seguros o SOAT; por eso el reporte muestra tambien la base promedio movil "
            "de 12 meses. Para tarifas forward-looking use la base 12m y revise la "
            "base real para conciliacion contable.",
        ]
    )
    for warning in report["warnings"]:
        lines.append(f"- **Alerta:** {warning}")
    lines.extend(
        [
            "",
            "---",
            "",
            "## 8. Supuestos y alcance",
            "",
            f"- Periodo contable: {period['start']} a {period['end']}.",
            f"- Modo de asignacion: `{meta['allocation_mode']}`. En modo `daily` cada "
            "cargue recibe los dias indicados; en modo `monthly` los cargues de una "
            "placa absorben el 100% del costo mensual de esa placa.",
            f"- Dias base para conductor: {meta['driver_days']}; para vehiculo: "
            f"{meta['days_in_month_for_vehicle']} dias del mes calendario.",
            f"- Ventana de promedio movil de vehiculos: {meta['trailing_months']} meses.",
            "- No incluye fletes de terceros ni facturas de transportadoras externas; "
            "si un cargue se subcontrata, debe agregarse el costo de esa factura como "
            "entrada adicional.",
            "- La utilidad antes de transporte viene del reporte de flete base; este "
            "reporte no recalcula ventas ni costo de mercancia.",
            "",
        ]
    )
    return "\n".join(lines)


def _html_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    head = "".join(f"<th>{html_lib.escape(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{html_lib.escape(str(c))}</td>" for c in row) + "</tr>"
        for row in rows
    )
    return f"<div class='tblwrap'><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def render_html(report: dict[str, Any]) -> str:
    s = report["summary"]
    meta = report["meta"]
    period = meta["period"]
    cargue_rows = [
        [
            r["cargue"],
            r["vehiculo"],
            _fmt_num(r["dias"], 1),
            format_cop(r["ventas"]),
            format_cop(r["utilidad_antes"]),
            format_cop(r["flete_cobrado"]),
            format_cop(r["total_cost_real"]),
            format_cop(r["utilidad_despues_real"]),
            format_pct(r["rent_despues_real_pct"]),
            format_pct(r["cobertura_real_pct"]),
            format_cop(r["total_cost_12m"]),
            format_pct(r["cobertura_12m_pct"]),
        ]
        for r in report["by_cargue"]
    ]
    plate_rows = [
        [
            p["vehiculo"],
            format_cop(p["driver_core_monthly"]),
            format_cop(p["driver_standard_monthly"]),
            format_cop(p["driver_standard_daily"]),
            format_cop(p["vehicle_monthly_total"]),
            format_cop(p["vehicle_daily_actual"]),
            format_cop(p["vehicle_12m_daily"]),
            format_pct(p["monthly_absorption_real_pct"]),
        ]
        for p in report["by_plate"]
    ]
    warnings_html = "".join(
        f"<li>{html_lib.escape(w)}</li>" for w in report["warnings"]
    )
    inputs_html = "".join(
        f"<li>{html_lib.escape(i)}</li>" for i in report["inputs_required"]
    )
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html_lib.escape(meta['title'])}</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 0; background: #f6f7f4; color: #1c2b22; }}
.wrap {{ max-width: 1500px; margin: 0 auto; padding: 24px; }}
h1 {{ color: #1f4d3a; margin-bottom: 4px; }}
.meta {{ color: #526257; font-size: 13px; line-height: 1.6; margin-bottom: 18px; }}
.cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin: 18px 0; }}
.card {{ background: white; border: 1px solid #dbe2dc; border-radius: 8px; padding: 14px; }}
.card .label {{ color: #5d6d62; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }}
.card .value {{ font-size: 20px; font-weight: 700; color: #1f4d3a; margin-top: 6px; }}
.card .sub {{ font-size: 12px; color: #5d6d62; margin-top: 4px; }}
section {{ background: white; border: 1px solid #dbe2dc; border-radius: 8px; padding: 18px; margin: 16px 0; }}
h2 {{ color: #1f4d3a; margin-top: 0; font-size: 19px; }}
.tblwrap {{ overflow-x: auto; }}
table {{ border-collapse: collapse; width: 100%; font-size: 12px; }}
th, td {{ border-bottom: 1px solid #e4e9e5; padding: 7px 8px; text-align: right; white-space: nowrap; }}
th:first-child, td:first-child, th:nth-child(2), td:nth-child(2) {{ text-align: left; }}
th {{ background: #1f4d3a; color: white; position: sticky; top: 0; }}
tr:nth-child(even) td {{ background: #f8faf8; }}
ul {{ line-height: 1.6; }}
.warn {{ color: #8a2d1f; }}
</style>
</head>
<body>
<div class="wrap">
<h1>{html_lib.escape(meta['title'])}</h1>
<div class="meta">
Generado: {html_lib.escape(meta['generated_at'])}<br>
Periodo: {period['start']} a {period['end']} ({html_lib.escape(period['label'])}) · Modo: {meta['allocation_mode']} · Factor conductor: {meta['loading_factor']:g}x<br>
Fuente: {html_lib.escape(Path(meta['source_workbook']).name)} + J3System Contabilidad y Nomina
</div>
<div class="cards">
<div class="card"><div class="label">Cargues</div><div class="value">{s['cargues_count']}</div><div class="sub">{s['plates_count']} placas · {_fmt_num(s['total_days'], 1)} dias</div></div>
<div class="card"><div class="label">Ventas netas</div><div class="value">{format_cop(s['ventas'])}</div><div class="sub">Utilidad antes {format_cop(s['utilidad_antes'])} ({format_pct(s['rent_antes_pct'])})</div></div>
<div class="card"><div class="label">Flete cobrado</div><div class="value">{format_cop(s['flete_cobrado'])}</div><div class="sub">Cubre {format_pct(s['cobertura_real_pct'])} real mes</div></div>
<div class="card"><div class="label">Costo transporte real mes</div><div class="value">{format_cop(s['total_cost_real'])}</div><div class="sub">Base 12m: {format_cop(s['total_cost_12m'])}</div></div>
<div class="card"><div class="label">Utilidad despues transporte</div><div class="value">{format_cop(s['utilidad_despues_real'])}</div><div class="sub">{format_pct(s['rent_despues_real_pct'])} real mes · {format_pct(s['rent_despues_12m_pct'])} base 12m</div></div>
<div class="card"><div class="label">Absorcion mensual</div><div class="value">{format_pct(s['monthly_absorption_real_pct'])}</div><div class="sub">Costo mensual placas: {format_cop(s['monthly_cost_real_total'])}</div></div>
</div>
<section>
<h2>Entradas necesarias ademas de facturas</h2>
<ul>{inputs_html}</ul>
</section>
<section>
<h2>Resumen por placa</h2>
{_html_table(["Placa","Core nomina","x1.5 mensual","x1.5 diario","Vehiculo mes","Vehiculo dia","Vehiculo 12m dia","Absorcion mes"], plate_rows)}
</section>
<section>
<h2>Resultado por cargue</h2>
{_html_table(["Cargue","Placa","Dias","Ventas","Util. antes","Flete","Costo real mes","Util. despues","Rent. despues","Cubre real","Costo 12m","Cubre 12m"], cargue_rows)}
</section>
<section>
<h2>Alertas</h2>
<ul class="warn">{warnings_html}</ul>
</section>
</div>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# XLSX export
# ---------------------------------------------------------------------------


def export_xlsx(report: dict[str, Any], output_path: str | Path) -> Path:
    """Escribir libro Excel con Resumen, Por_Cargue, Por_Vehiculo, Nomina y Supuestos."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    header_fill = PatternFill("solid", fgColor="1F4D3A")
    header_font = Font(bold=True, color="FFFFFF")

    def _write_sheet(title: str, headers: list[str], rows: list[list[Any]]) -> None:
        ws = wb.create_sheet(title=title[:31])
        ws.append(headers)
        for col_i in range(1, len(headers) + 1):
            cell = ws.cell(1, col_i)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center")
        for row in rows:
            ws.append(row)
        for col_i in range(1, len(headers) + 1):
            letter = get_column_letter(col_i)
            max_len = max(
                len(str(ws.cell(r_i, col_i).value or ""))
                for r_i in range(1, min(ws.max_row, 120) + 1)
            )
            ws.column_dimensions[letter].width = min(max(max_len + 3, 12), 44)

    ws0 = wb.active
    ws0.title = "Resumen"
    ws0.append(["Metrica", "Valor"])
    for col_i in (1, 2):
        ws0.cell(1, col_i).fill = header_fill
        ws0.cell(1, col_i).font = header_font
    s = report["summary"]
    meta = report["meta"]
    summary_rows = [
        (
            "periodo",
            meta["period"]["label"]
            + f" ({meta['period']['start']} a {meta['period']['end']})",
        ),
        ("modo_asignacion", meta["allocation_mode"]),
        ("factor_conductor", meta["loading_factor"]),
        ("dias_por_cargue_default", meta["days_per_cargue_default"]),
        ("cargues_count", s["cargues_count"]),
        ("plates_count", s["plates_count"]),
        ("total_dias", s["total_days"]),
        ("ventas", round(s["ventas"], 2)),
        ("utilidad_antes", round(s["utilidad_antes"], 2)),
        ("rent_antes_pct", round(s["rent_antes_pct"], 4)),
        ("flete_cobrado", round(s["flete_cobrado"], 2)),
        ("costo_probable_anterior", round(s["prior_estimated_cost"], 2)),
        ("driver_core_monthly_total", round(s["driver_core_monthly_total"], 2)),
        ("driver_standard_monthly_total", round(s["driver_standard_monthly_total"], 2)),
        ("driver_standard_daily_total", round(s["driver_standard_daily_total"], 2)),
        ("driver_actual_monthly_total", round(s["driver_actual_monthly_total"], 2)),
        ("driver_actual_loading_ratio", round(s["driver_actual_loading_ratio"], 4)),
        ("vehicle_monthly_total", round(s["vehicle_monthly_total"], 2)),
        ("vehicle_daily_total", round(s["vehicle_daily_total"], 2)),
        ("vehicle_12m_monthly_avg_total", round(s["vehicle_12m_monthly_avg_total"], 2)),
        ("vehicle_12m_daily_total", round(s["vehicle_12m_daily_total"], 2)),
        ("monthly_cost_real_total", round(s["monthly_cost_real_total"], 2)),
        ("monthly_cost_12m_total", round(s["monthly_cost_12m_total"], 2)),
        ("total_cost_real", round(s["total_cost_real"], 2)),
        ("total_cost_12m", round(s["total_cost_12m"], 2)),
        ("utilidad_despues_real", round(s["utilidad_despues_real"], 2)),
        ("rent_despues_real_pct", round(s["rent_despues_real_pct"], 4)),
        ("cobertura_real_pct", round(s["cobertura_real_pct"], 4)),
        ("brecha_flete_real", round(s["brecha_flete_real"], 2)),
        ("utilidad_despues_12m", round(s["utilidad_despues_12m"], 2)),
        ("rent_despues_12m_pct", round(s["rent_despues_12m_pct"], 4)),
        ("cobertura_12m_pct", round(s["cobertura_12m_pct"], 4)),
        ("brecha_flete_12m", round(s["brecha_flete_12m"], 2)),
        ("monthly_absorption_real_pct", round(s["monthly_absorption_real_pct"], 4)),
        ("monthly_absorption_12m_pct", round(s["monthly_absorption_12m_pct"], 4)),
        ("full_month_cost_real", round(s["full_month_cost_real"], 2)),
        ("full_month_cost_12m", round(s["full_month_cost_12m"], 2)),
        (
            "full_month_utilidad_despues_real",
            round(s["full_month_utilidad_despues_real"], 2),
        ),
        (
            "full_month_rent_despues_real_pct",
            round(s["full_month_rent_despues_real_pct"], 4),
        ),
        (
            "full_month_cobertura_real_pct",
            round(s["full_month_cobertura_real_pct"], 4),
        ),
        (
            "full_month_utilidad_despues_12m",
            round(s["full_month_utilidad_despues_12m"], 2),
        ),
        (
            "full_month_rent_despues_12m_pct",
            round(s["full_month_rent_despues_12m_pct"], 4),
        ),
        (
            "full_month_cobertura_12m_pct",
            round(s["full_month_cobertura_12m_pct"], 4),
        ),
        ("tarifa_equilibrio_real_cop_t", round(s["tarifa_equilibrio_real_cop_t"], 2)),
    ]
    for k, v in summary_rows:
        ws0.append([k, v])
    ws0.column_dimensions["A"].width = 36
    ws0.column_dimensions["B"].width = 48

    _write_sheet(
        "Por_Cargue",
        [
            "Cargue",
            "Fecha",
            "Vehiculo",
            "Centro_Costo_ID",
            "Dias",
            "Fisico_kg",
            "Facturable_kg",
            "Ventas_netas",
            "Utilidad_antes",
            "Rent_antes_%",
            "Flete_cobrado",
            "Tarifa_recomendada",
            "Costo_probable_anterior",
            "Driver_core_mes",
            "Driver_estandar_mes_1.5x",
            "Driver_estandar_dia",
            "Driver_nomina_real_mes",
            "Driver_costo_asignado",
            "Vehiculo_mes_real",
            "Vehiculo_dia_real",
            "Vehiculo_costo_asignado",
            "Vehiculo_12m_dia",
            "Vehiculo_costo_asignado_12m",
            "Costo_total_real",
            "Costo_total_12m",
            "Utilidad_despues_real",
            "Rent_despues_real_%",
            "Cubre_real_%",
            "Brecha_flete_real",
            "Tarifa_equilibrio_real_cop_t",
            "Utilidad_despues_12m",
            "Rent_despues_12m_%",
            "Cubre_12m_%",
            "Brecha_flete_12m",
            "Tarifa_equilibrio_12m_cop_t",
            "Delta_vs_probable_anterior",
        ],
        [
            [
                r["cargue"],
                r["fecha"],
                r["vehiculo"],
                r["center_id"],
                round(r["dias"], 2),
                round(r["physical_kg"], 1),
                round(r["billable_kg"], 1),
                round(r["ventas"], 0),
                round(r["utilidad_antes"], 0),
                round(r["rent_antes_pct"], 2),
                round(r["flete_cobrado"], 0),
                round(r["recommended_fee"], 0),
                round(r["prior_estimated_cost"], 0),
                round(r["driver_core_monthly"], 0),
                round(r["driver_standard_monthly"], 0),
                round(r["driver_standard_daily"], 0),
                round(r["driver_actual_monthly"], 0),
                round(r["driver_cost_allocated"], 0),
                round(r["vehicle_monthly_actual"], 0),
                round(r["vehicle_daily_actual"], 0),
                round(r["vehicle_cost_allocated"], 0),
                round(r["vehicle_12m_daily"], 0),
                round(r["vehicle_cost_allocated_12m"], 0),
                round(r["total_cost_real"], 0),
                round(r["total_cost_12m"], 0),
                round(r["utilidad_despues_real"], 0),
                round(r["rent_despues_real_pct"], 2),
                round(r["cobertura_real_pct"], 2),
                round(r["brecha_flete_real"], 0),
                round(r["tarifa_equilibrio_real_cop_t"], 0),
                round(r["utilidad_despues_12m"], 0),
                round(r["rent_despues_12m_pct"], 2),
                round(r["cobertura_12m_pct"], 2),
                round(r["brecha_flete_12m"], 0),
                round(r["tarifa_equilibrio_12m_cop_t"], 0),
                round(r["delta_vs_prior_estimated"], 0),
            ]
            for r in report["by_cargue"]
        ],
    )

    vehicle_headers = [
        "Vehiculo",
        "Centro_Costo_ID",
        "Centro_Costo",
        "Conductores",
        "Sueldo",
        "Horas_extras",
        "Auxilio",
        "Core_nomina",
        "Nomina_estandar_1.5x_mes",
        "Nomina_estandar_dia",
        "Nomina_real_mes",
        "Ratio_real",
        *[CATEGORY_LABELS[k] + "_mes" for k in ALL_CATEGORY_KEYS],
        "Vehiculo_total_mes",
        "Vehiculo_dia_real",
        "Vehiculo_12m_mes_prom",
        "Vehiculo_12m_dia",
        "Cargues_archivo",
        "Dias_archivo",
        "Costo_asignado_real",
        "Costo_asignado_12m",
        "Costo_mensual_real",
        "Costo_mensual_12m",
        "Absorcion_mes_%",
        "Absorcion_12m_%",
    ]
    _write_sheet(
        "Por_Vehiculo",
        vehicle_headers,
        [
            [
                p["vehiculo"],
                p["center_id"],
                p["center_name"],
                p["drivers"],
                round(p["driver_sueldo"], 0),
                round(p["driver_horas_extras"], 0),
                round(p["driver_auxilio"], 0),
                round(p["driver_core_monthly"], 0),
                round(p["driver_standard_monthly"], 0),
                round(p["driver_standard_daily"], 0),
                round(p["driver_actual_monthly"], 0),
                round(p["driver_actual_loading_ratio"], 3),
                *[
                    round(p["vehicle_monthly_categories"][k], 0)
                    for k in ALL_CATEGORY_KEYS
                ],
                round(p["vehicle_monthly_total"], 0),
                round(p["vehicle_daily_actual"], 0),
                round(p["vehicle_12m_monthly_avg"], 0),
                round(p["vehicle_12m_daily"], 0),
                p["cargues_count"],
                round(p["days_in_report"], 2),
                round(p["assigned_cost_real"], 0),
                round(p["assigned_cost_12m"], 0),
                round(p["monthly_cost_real"], 0),
                round(p["monthly_cost_12m"], 0),
                round(p["monthly_absorption_real_pct"], 2),
                round(p["monthly_absorption_12m_pct"], 2),
            ]
            for p in report["by_plate"]
        ],
    )

    _write_sheet(
        "Nomina_Conductores",
        [
            "Vehiculo",
            "Centro_Costo_ID",
            "Empleado_ID",
            "Empleado",
            "Sueldo",
            "Horas_extras",
            "Auxilio",
            "Core",
            "Estandar_1.5x_mes",
            "Estandar_dia",
            "Devengado_total_empleado",
        ],
        [
            [
                d["vehiculo"],
                d["center_id"],
                d["employee_id"],
                d["employee_name"],
                round(d["sueldo"], 0),
                round(d["horas_extras"], 0),
                round(d["auxilio"], 0),
                round(d["core"], 0),
                round(d["standard_monthly"], 0),
                round(d["standard_daily"], 0),
                round(d["devengado_total"], 0),
            ]
            for d in report["drivers"]
        ],
    )

    notes_rows: list[list[Any]] = []
    for item in report["inputs_required"]:
        notes_rows.append(["Entrada requerida", item])
    for warning in report["warnings"]:
        notes_rows.append(["Alerta", warning])
    _write_sheet("Supuestos", ["Tipo", "Detalle"], notes_rows)

    wb.save(out)
    return out
