"""Costo real de transporte por cargue (Contabilidad + Nómina J3System).

Toma el resultado del reporte de flete por cargue (hoja ``Por_Cargue``) y le
agrega el costo operativo real de conductores y vehículos según el libro mayor
de J3System:

- Conductor: core mensual = 520506 + 520515 + 520527 (sueldo + horas extras +
  auxilio de transporte) × 1,5.
- Vehículo: costos contables del centro de costo de la placa (combustible,
  peajes, mantenimiento, seguros/SOAT, depreciación, impuesto, viajes/comidas/
  parqueo, cargue/descargue y otros) en el mes y promedio móvil de 12 meses.
- Centro genérico ``VEHICULOS``: nómina y gastos comunes de la flota,
  repartidos entre placas según sus días con peajes.
- Día operativo: costo mensual / días hábiles del mes (lunes a sábado sin
  festivos colombianos).
- Cargue: costo diario × días reales del viaje. Los días salen, en orden, del
  log de viajes explícito (despachos), de la columna ``Dias`` del archivo, de
  las fechas de los recibos de peaje escritas en el detalle contable o del
  valor por defecto.

Solo lectura. Las consultas están parametrizadas con ``%s`` y excluyen los
documentos canónicos de prueba/traslados y los cierres ``CIE``.
"""

from __future__ import annotations

import calendar
import csv
import html as html_lib
import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from business_analyzer.analysis.customer_contact import es_festivo_colombia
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

# Peajes: la fecha real del paso viene escrita en el detalle contable.
TOLL_ACCOUNTS: tuple[str, ...] = ("52559501", "51559501", "515595")
TRANSPORT_DEPRECIATION_ACCOUNTS: tuple[str, ...] = ("526035", "516035")
GENERIC_CENTER_PREFIX = "VEHICULOS"
TRIP_LOOKAHEAD_DAYS = 4
TOLL_POSTING_LAG_DAYS = 45
SPIKE_RATIO = 1.5
_TOLL_DATE_RE = re.compile(r"(\d{1,2})\s*[-/]+\s*(\d{1,2})\s*[-/]+\s*(\d{4})")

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

_TRIP_LOG_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "cargue": ("cargue", "cargue_id", "id_cargue", "viaje", "despacho", "documento"),
    "fecha": ("fecha", "fecha_cargue", "fecha_viaje", "fecha_despacho"),
    "vehiculo": ("vehiculo", "placa", "placa_vehiculo"),
    "dias": ("dias", "dias_viaje", "dias_cargue", "dias_por_cargue", "dias_reales"),
}


@dataclass(frozen=True)
class TransportCostConfig:
    """Parámetros del modelo de costo operativo."""

    loading_factor: float = 1.5
    working_days: int | None = None  # None: lunes a sábado sin festivos
    trailing_months: int = 12

    def __post_init__(self) -> None:
        if self.loading_factor <= 0:
            raise ValueError("loading_factor debe ser positivo")
        if self.working_days is not None and self.working_days <= 0:
            raise ValueError("working_days debe ser positivo")
        if self.trailing_months <= 0:
            raise ValueError("trailing_months debe ser positivo")


@dataclass(frozen=True)
class TripDayLogEntry:
    """Fila del log de viajes explícito de despachos."""

    row_number: int
    cargue: str = ""
    fecha: date | None = None
    vehiculo: str = ""
    dias: float = 0.0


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


def _read_trip_log_rows(source: Path) -> list[list[Any]]:
    suffix = source.suffix.lower()
    if suffix in {".csv", ".tsv"}:
        text = source.read_text(encoding="utf-8-sig")
        lines = text.splitlines()
        if not lines:
            return []
        delimiter = max((",", ";", "\t"), key=lines[0].count)
        return [list(row) for row in csv.reader(lines, delimiter=delimiter)]
    if suffix in {".xlsx", ".xlsm"}:
        wb = openpyxl.load_workbook(source, data_only=True, read_only=True)
        try:
            if not wb.sheetnames:
                return []
            sheet_name = (
                "Viajes"
                if "Viajes" in wb.sheetnames
                else next(
                    (
                        name
                        for name in wb.sheetnames
                        if _norm_header(name) in {"viajes", "dias", "log_viajes"}
                    ),
                    wb.sheetnames[0],
                )
            )
            ws = wb[sheet_name]
            return [list(row) for row in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
    raise ValueError(
        "Formato de log de viajes no soportado; use .csv, .tsv, .xlsx o .xlsm."
    )


def load_trip_day_log(path: str | Path) -> list[TripDayLogEntry]:
    """Leer log de viajes explícito de despachos (CSV/TSV/XLSX).

    Debe traer ``Dias`` y, por fila, ``Cargue`` o la pareja ``Fecha`` +
    ``Vehiculo``. Una fila con ``Cargue`` usa ese identificador; si se omite,
    la fecha y placa deben identificar un único cargue o se reparten los días
    entre los cargues de esa placa y fecha.
    """
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"No existe el log de viajes: {source}")
    rows = _read_trip_log_rows(source)
    header_idx: int | None = None
    col_map: dict[str, int] = {}
    for idx, row in enumerate(rows[:20]):
        norm_headers = {c: _norm_header(value) for c, value in enumerate(row)}
        found: dict[str, int] = {}
        for field, aliases in _TRIP_LOG_HEADER_ALIASES.items():
            for c, header in norm_headers.items():
                if header in aliases:
                    found[field] = c
                    break
        if "dias" in found and (
            "cargue" in found or {"fecha", "vehiculo"} <= set(found)
        ):
            header_idx = idx
            col_map = found
            break
    if header_idx is None:
        raise ValueError(
            "El log de viajes debe traer la columna Dias y Cargue (o Fecha y "
            "Vehiculo). Ejemplo: Cargue,Vehiculo,Fecha,Dias"
        )

    entries: list[TripDayLogEntry] = []
    for row_index, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
        if not row or all(value is None or str(value).strip() == "" for value in row):
            continue

        def cell(field: str) -> Any:
            col = col_map.get(field)
            if col is None or col >= len(row):
                return None
            return row[col]

        cargue = str(cell("cargue") or "").strip()
        if cargue.upper().startswith("TOTAL"):
            continue
        vehiculo = str(cell("vehiculo") or "").strip()
        fecha_raw = cell("fecha")
        fecha: date | None = None
        if fecha_raw is not None and str(fecha_raw).strip():
            try:
                fecha = _parse_date(fecha_raw)
            except ValueError as exc:
                raise ValueError(f"Log de viajes fila {row_index}: {exc}") from exc
        if not cargue and not (fecha and vehiculo):
            raise ValueError(
                f"Log de viajes fila {row_index}: indique Cargue o Fecha+Vehiculo."
            )
        dias = _as_float(cell("dias"), default=0.0)
        if not math.isfinite(dias) or dias <= 0:
            raise ValueError(
                f"Log de viajes fila {row_index}: Dias debe ser un numero mayor a cero."
            )
        entries.append(
            TripDayLogEntry(
                row_number=row_index,
                cargue=cargue,
                fecha=fecha,
                vehiculo=vehiculo,
                dias=dias,
            )
        )
    if not entries:
        raise ValueError("El log de viajes no contiene filas de dias por cargue.")
    return entries


def resolve_trip_day_log(
    cargues: Sequence[FreightCargueInput],
    entries: Sequence[TripDayLogEntry],
) -> dict[int, float]:
    """Asignar días del log explícito a los índices de cargues de ``Por_Cargue``."""
    exact: dict[str, list[int]] = defaultdict(list)
    short: dict[str, list[int]] = defaultdict(list)
    for idx, cargue in enumerate(cargues):
        label_key = _norm_token(cargue.label)
        exact[label_key].append(idx)
        token = label_key.split(" ", 1)[0]
        if token and token != label_key:
            short[token].append(idx)

    overrides: dict[int, float] = defaultdict(float)
    for entry in entries:
        if entry.cargue:
            key = _norm_token(entry.cargue)
            matches = exact.get(key) or short.get(key) or []
            if not matches:
                raise ValueError(
                    f"Log de viajes fila {entry.row_number}: el cargue "
                    f"{entry.cargue!r} no existe en Por_Cargue."
                )
            if len(matches) > 1:
                raise ValueError(
                    f"Log de viajes fila {entry.row_number}: el cargue "
                    f"{entry.cargue!r} coincide con varios cargues de Por_Cargue."
                )
            idx = matches[0]
            cargue = cargues[idx]
            if entry.fecha is not None and entry.fecha != cargue.fecha:
                raise ValueError(
                    f"Log de viajes fila {entry.row_number}: la fecha "
                    f"{entry.fecha.isoformat()} no coincide con el cargue "
                    f"{cargue.label!r} ({cargue.fecha.isoformat()})."
                )
            if entry.vehiculo and _norm_token(entry.vehiculo) != _norm_token(
                cargue.vehiculo
            ):
                raise ValueError(
                    f"Log de viajes fila {entry.row_number}: la placa "
                    f"{entry.vehiculo!r} no coincide con el cargue "
                    f"{cargue.label!r} ({cargue.vehiculo!r})."
                )
            overrides[idx] += entry.dias
            continue

        vehicle_key = _norm_token(entry.vehiculo)
        matches = [
            idx
            for idx, cargue in enumerate(cargues)
            if cargue.fecha == entry.fecha
            and _norm_token(cargue.vehiculo) == vehicle_key
        ]
        if not matches:
            raise ValueError(
                f"Log de viajes fila {entry.row_number}: no existe cargue para "
                f"{entry.fecha.isoformat() if entry.fecha else 'sin fecha'} / "
                f"{entry.vehiculo!r} en Por_Cargue."
            )
        share = entry.dias / len(matches)
        for idx in matches:
            overrides[idx] += share
    return dict(overrides)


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


def working_days_in_month(year: int, month: int) -> int:
    """Días operativos de la flota: lunes a sábado sin festivos colombianos."""
    last_day = calendar.monthrange(year, month)[1]
    return sum(
        1
        for day in range(1, last_day + 1)
        if (current := date(year, month, day)).weekday() < 6
        and not es_festivo_colombia(current)
    )


def parse_toll_date(detalle: Any, posted: date) -> date | None:
    """Fecha del paso por peaje escrita en el detalle contable.

    El texto trae la fecha del recibo (``THS524 PEAJE ALTAMIRA 20-11-2026``).
    Tolera separadores dobles (``28--10-2026``) y corrige fechas posteriores a
    la fecha de registro (``25-12-2026`` registrado en noviembre) llevándolas
    al mes de registro.
    """
    match = _TOLL_DATE_RE.search(str(detalle or ""))
    if not match:
        return None
    day, month, year = (int(part) for part in match.groups())
    try:
        toll_date = date(year, month, day)
    except ValueError:
        return None
    if toll_date > posted:
        try:
            toll_date = date(posted.year, posted.month, day)
        except ValueError:
            return None
        if toll_date > posted:
            return None
    return toll_date


def _fetch_toll_passes(
    db: Any, start: date, end_exclusive: date
) -> dict[int, dict[date, int]]:
    """Pasos por peaje por centro de flota y fecha real del recibo."""
    excluded_sql = excluded_document_sql_in_list()
    accounts = ", ".join(f"'{code}'" for code in TOLL_ACCOUNTS)
    posted_until = end_exclusive + timedelta(days=TOLL_POSTING_LAG_DAYS)
    sql = f"""
SELECT det.SubCentroCostoID AS center_id,
       m.MovimientoFecha AS fecha,
       ISNULL(det.MovimientoDetalleDetalle, m.MovimientoDetalle) AS detalle
FROM ConMovimiento m
JOIN ConMovimientoDetalle det ON det.MovimientoID = m.MovimientoID
JOIN AdmDocumentos dc ON dc.DocumentosID = m.DocumentosID
JOIN AdmCuentasPuc p ON p.CuentasPucID = det.CuentasPucID
JOIN AdmSubCentroCosto s ON s.SubCentroCostoID = det.SubCentroCostoID
WHERE s.CentroCostoID = 3
  AND m.MovimientoFecha >= %s
  AND m.MovimientoFecha < %s
  AND dc.DocumentosCodigo NOT IN ({excluded_sql})
  AND dc.DocumentosCodigo <> 'CIE'
  AND p.CuentasPucCodigo IN ({accounts})
  AND (CASE WHEN det.MovimientoDetalleTipo = 'D'
            THEN det.MovimientoDetalleValor
            ELSE -det.MovimientoDetalleValor END) > 0
"""
    window_end = end_exclusive + timedelta(days=TRIP_LOOKAHEAD_DAYS)
    out: dict[int, dict[date, int]] = defaultdict(lambda: defaultdict(int))
    for row in db.execute_query(sql, (start.isoformat(), posted_until.isoformat())):
        posted = row.get("fecha")
        if isinstance(posted, datetime):
            posted = posted.date()
        elif not isinstance(posted, date):
            posted = _parse_date(posted)
        toll_date = parse_toll_date(row.get("detalle"), posted)
        if toll_date is None or not (start <= toll_date < window_end):
            continue
        out[int(row["center_id"])][toll_date] += 1
    return {cid: dict(days) for cid, days in out.items()}


def _fetch_unallocated_transport_depreciation(
    db: Any, start: date, end_exclusive: date
) -> float:
    """Depreciación de equipo de transporte registrada fuera de la flota."""
    excluded_sql = excluded_document_sql_in_list()
    accounts = ", ".join(f"'{code}'" for code in TRANSPORT_DEPRECIATION_ACCOUNTS)
    sql = f"""
SELECT CAST(SUM(CASE WHEN det.MovimientoDetalleTipo = 'D'
                     THEN det.MovimientoDetalleValor
                     ELSE -det.MovimientoDetalleValor END) AS bigint)
       AS depreciation_cop
FROM ConMovimiento m
JOIN ConMovimientoDetalle det ON det.MovimientoID = m.MovimientoID
JOIN AdmDocumentos dc ON dc.DocumentosID = m.DocumentosID
JOIN AdmCuentasPuc p ON p.CuentasPucID = det.CuentasPucID
LEFT JOIN AdmSubCentroCosto s ON s.SubCentroCostoID = det.SubCentroCostoID
WHERE ISNULL(s.CentroCostoID, -1) <> 3
  AND m.MovimientoFecha >= %s
  AND m.MovimientoFecha < %s
  AND dc.DocumentosCodigo NOT IN ({excluded_sql})
  AND dc.DocumentosCodigo <> 'CIE'
  AND p.CuentasPucCodigo IN ({accounts})
"""
    rows = db.execute_query(sql, (start.isoformat(), end_exclusive.isoformat()))
    return float((rows[0].get("depreciation_cop") if rows else 0.0) or 0.0)


def infer_trip_days(
    cargues: Sequence[FreightCargueInput],
    plate_toll_passes: Mapping[str, Mapping[date, int]],
    month_end: date,
) -> list[tuple[float | None, str]]:
    """Días reales de viaje por cargue reconstruidos desde los peajes.

    Para cada cargue toma el primer día con peajes entre la fecha del cargue y
    ``TRIP_LOOKAHEAD_DAYS`` días después (sin llegar al siguiente cargue de la
    misma placa) y extiende el bloque mientras haya peajes en días
    consecutivos. Si el bloque termina al cierre del mes con un número impar de
    pasos, se suma un día de retorno no visible en el mes. Los cargues de la
    misma placa y fecha comparten el viaje y se reparten sus días.
    Retorna ``(dias, nota)``; ``dias`` es ``None`` si no hay peajes.
    """
    groups: dict[tuple[str, date], list[int]] = defaultdict(list)
    for idx, item in enumerate(cargues):
        groups[(item.vehiculo, item.fecha)].append(idx)
    result: list[tuple[float | None, str]] = [(None, "")] * len(cargues)
    for (plate, fecha), indexes in groups.items():
        passes = plate_toll_passes.get(plate, {})
        days = sorted(passes)
        later = sorted({f for (p, f) in groups if p == plate and f > fecha})
        limit = later[0] if later else date.max
        lookahead = fecha + timedelta(days=TRIP_LOOKAHEAD_DAYS)
        candidates = [d for d in days if fecha <= d <= lookahead and d < limit]
        if not candidates:
            note = "sin peajes en la ventana del cargue"
            for idx in indexes:
                result[idx] = (None, note)
            continue
        trip = [candidates[0]]
        for current in days:
            if current > trip[-1] and (current - trip[-1]).days <= 1:
                if current >= limit:
                    break
                trip.append(current)
        span = float((trip[-1] - trip[0]).days + 1)
        total_passes = sum(passes[d] for d in trip)
        return_added = total_passes % 2 == 1 and trip[-1] >= month_end - timedelta(
            days=1
        )
        if return_added:
            span += 1.0
        note = "peajes " + ",".join(d.strftime("%d/%m") for d in trip)
        if return_added:
            note += " +1 dia retorno"
        share = span / len(indexes)
        if len(indexes) > 1:
            note += f" (viaje compartido por {len(indexes)} cargues)"
        for idx in indexes:
            result[idx] = (share, note)
    return result


def _build_plate_metrics(
    *,
    plate_map: Mapping[str, int],
    centers: Mapping[int, str],
    vehicle_month: Mapping[int, Mapping[str, float]],
    vehicle_12m: Mapping[int, Mapping[str, float]],
    payroll_centers: Mapping[int, Mapping[str, float]],
    generic_month_share: Mapping[int, float],
    generic_12m_share: Mapping[int, float],
    road_days: Mapping[int, int],
    config: TransportCostConfig,
    working_days: int,
) -> dict[str, dict[str, Any]]:
    metrics: dict[str, dict[str, Any]] = {}
    for plate, center_id in plate_map.items():
        pay = payroll_centers.get(center_id, {})
        core = float(pay.get("core") or 0.0)
        standard_monthly = core * config.loading_factor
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
        generic_month = float(generic_month_share.get(center_id, 0.0))
        generic_12m = float(generic_12m_share.get(center_id, 0.0))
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
            "driver_standard_daily": standard_monthly / working_days,
            "driver_actual_monthly": actual_monthly,
            "driver_actual_daily": actual_monthly / working_days,
            "driver_actual_loading_ratio": _safe_div(actual_monthly, core),
            "vehicle_monthly_categories": month_cats,
            "vehicle_monthly_total": vehicle_month_total,
            "vehicle_daily_actual": vehicle_month_total / working_days,
            "vehicle_12m_categories": twelve_cats,
            "vehicle_12m_total": vehicle_12m_total,
            "vehicle_12m_monthly_avg": vehicle_12m_avg_month,
            "vehicle_12m_daily": vehicle_12m_avg_month / working_days,
            "vehicle_other_total": (
                month_cats["viajes_comidas_parqueo"]
                + month_cats["cargue_descargue"]
                + month_cats["depreciacion"]
                + month_cats["impuesto"]
                + month_cats["otros"]
            ),
            "generic_monthly": generic_month,
            "generic_daily": generic_month / working_days,
            "generic_12m_monthly": generic_12m,
            "generic_12m_daily": generic_12m / working_days,
            "road_days_month": int(road_days.get(center_id, 0)),
        }
    return metrics


def run_transport_cost_report(
    freight_xlsx: str | Path,
    *,
    db_j3: Any | None = None,
    days_per_cargue: float = 1.0,
    trip_log: str | Path | None = None,
    config: TransportCostConfig | None = None,
) -> dict[str, Any]:
    """Construir el reporte de costo operativo real a partir de ``Por_Cargue``.

    Días por cargue, en orden de prioridad: log de viajes explícito, columna
    ``Dias`` del archivo, días reconstruidos con los peajes de J3System y, si
    no hay peajes, ``days_per_cargue``.
    """
    if days_per_cargue <= 0:
        raise ValueError("days_per_cargue debe ser positivo")
    cfg = config or TransportCostConfig()
    cargues = load_freight_cargues(freight_xlsx)
    trip_log_entries: list[TripDayLogEntry] = []
    trip_log_overrides: dict[int, float] = {}
    if trip_log:
        trip_log_entries = load_trip_day_log(trip_log)
        trip_log_overrides = resolve_trip_day_log(cargues, trip_log_entries)
    period = _resolve_period(cargues)
    start: date = period["start"]
    end_exclusive: date = period["end_exclusive"]
    working_days = cfg.working_days or working_days_in_month(
        period["year"], period["month"]
    )

    j3 = db_j3 or get_database("J3System")
    centers = _fetch_fleet_centers(j3)
    plate_map = _resolve_plate_centers([c.vehiculo for c in cargues], centers)
    target_centers = sorted(set(plate_map.values()))
    generic_ids = sorted(
        cid
        for cid, name in centers.items()
        if _norm_token(name).startswith(GENERIC_CENTER_PREFIX)
    )
    fleet_plate_ids = sorted(cid for cid in centers if cid not in generic_ids)
    cost_centers = sorted(set(target_centers) | set(generic_ids))

    vehicle_month = _fetch_vehicle_costs(j3, start, end_exclusive, cost_centers)
    start_12m = _shift_month_start(
        period["year"], period["month"], -(cfg.trailing_months - 1)
    )
    vehicle_12m = _fetch_vehicle_costs(j3, start_12m, end_exclusive, cost_centers)
    payroll_centers, employees = _fetch_payroll(j3, start, end_exclusive, cost_centers)
    payroll_generic_12m: dict[int, dict[str, float]] = {}
    if generic_ids:
        payroll_generic_12m, _ = _fetch_payroll(
            j3, start_12m, end_exclusive, generic_ids
        )
    toll_passes = _fetch_toll_passes(j3, start, end_exclusive)
    depreciation_month = _fetch_unallocated_transport_depreciation(
        j3, start, end_exclusive
    )

    # Centro genérico VEHICULOS: costo total (nómina real + clase 5) repartido
    # entre las placas de la flota según sus días con peajes en el mes.
    generic_month_total = sum(
        sum((vehicle_month.get(cid) or {}).values())
        + float((payroll_centers.get(cid) or {}).get("nomina_total") or 0.0)
        for cid in generic_ids
    )
    generic_12m_avg = (
        sum(
            sum((vehicle_12m.get(cid) or {}).values())
            + float((payroll_generic_12m.get(cid) or {}).get("nomina_total") or 0.0)
            for cid in generic_ids
        )
        / cfg.trailing_months
    )
    road_days = {
        cid: sum(1 for d in toll_passes.get(cid, {}) if start <= d < end_exclusive)
        for cid in fleet_plate_ids
    }
    total_road_days = sum(road_days.values())
    if total_road_days:
        weights = {cid: road_days[cid] / total_road_days for cid in fleet_plate_ids}
    else:
        weights = {cid: 1.0 / len(fleet_plate_ids) for cid in fleet_plate_ids}
    generic_month_share = {cid: generic_month_total * w for cid, w in weights.items()}
    generic_12m_share = {cid: generic_12m_avg * w for cid, w in weights.items()}

    plate_metrics = _build_plate_metrics(
        plate_map=plate_map,
        centers=centers,
        vehicle_month=vehicle_month,
        vehicle_12m=vehicle_12m,
        payroll_centers=payroll_centers,
        generic_month_share=generic_month_share,
        generic_12m_share=generic_12m_share,
        road_days=road_days,
        config=cfg,
        working_days=working_days,
    )

    plate_toll_passes = {
        plate: toll_passes.get(cid, {}) for plate, cid in plate_map.items()
    }
    inferred = infer_trip_days(cargues, plate_toll_passes, period["end"])

    warnings: list[str] = []
    default_day_cargues: list[str] = []
    cargue_days: list[float] = []
    cargue_day_source: list[str] = []
    cargue_trip_note: list[str] = []
    for idx, (item, (toll_days, note)) in enumerate(zip(cargues, inferred)):
        if idx in trip_log_overrides:
            cargue_days.append(float(trip_log_overrides[idx]))
            cargue_day_source.append("viajes")
            cargue_trip_note.append("log de viajes")
        elif item.days is not None:
            cargue_days.append(float(item.days))
            cargue_day_source.append("archivo")
            cargue_trip_note.append(note)
        elif toll_days is not None:
            cargue_days.append(float(toll_days))
            cargue_day_source.append("peajes")
            cargue_trip_note.append(note)
        else:
            cargue_days.append(float(days_per_cargue))
            cargue_day_source.append("defecto")
            cargue_trip_note.append(note)
            default_day_cargues.append(item.label)
    if default_day_cargues:
        warnings.append(
            f"{len(default_day_cargues)} cargue(s) sin columna Dias ni peajes "
            f"reconocibles; se usaron {days_per_cargue:g} dia(s) por defecto: "
            + "; ".join(default_day_cargues)
            + "."
        )

    by_cargue: list[dict[str, Any]] = []
    for item, row_days, day_source, trip_note in zip(
        cargues, cargue_days, cargue_day_source, cargue_trip_note
    ):
        m = plate_metrics[item.vehiculo]
        driver_cost = m["driver_standard_daily"] * row_days
        vehicle_cost = m["vehicle_daily_actual"] * row_days
        vehicle_cost_12m = m["vehicle_12m_daily"] * row_days
        generic_cost = m["generic_daily"] * row_days
        generic_cost_12m = m["generic_12m_daily"] * row_days
        total_cost = driver_cost + vehicle_cost + generic_cost
        total_cost_12m = driver_cost + vehicle_cost_12m + generic_cost_12m
        depreciation_sensitivity = (
            _safe_div(depreciation_month, len(fleet_plate_ids))
            / working_days
            * row_days
        )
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
                "dias_fuente": day_source,
                "viaje_peajes": trip_note,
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
                "generic_cost_allocated": generic_cost,
                "generic_cost_allocated_12m": generic_cost_12m,
                "total_cost_real": total_cost,
                "total_cost_12m": total_cost_12m,
                "pct_ventas_real": _safe_div(total_cost, ventas) * 100.0,
                "pct_ventas_12m": _safe_div(total_cost_12m, ventas) * 100.0,
                "pct_ventas_prior": _safe_div(item.prior_estimated_cost, ventas)
                * 100.0,
                "pct_ventas_neto_flete_real": _safe_div(total_cost - flete, ventas)
                * 100.0,
                "depreciation_sensitivity": depreciation_sensitivity,
                "pct_ventas_real_con_depreciacion": _safe_div(
                    total_cost + depreciation_sensitivity, ventas
                )
                * 100.0,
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
        monthly_cost_real = (
            m["driver_standard_monthly"]
            + m["vehicle_monthly_total"]
            + m["generic_monthly"]
        )
        monthly_cost_12m = (
            m["driver_standard_monthly"]
            + m["vehicle_12m_monthly_avg"]
            + m["generic_12m_monthly"]
        )
        by_plate.append(
            {
                **m,
                "cargues_count": len(rows),
                "days_in_report": sum(r["dias"] for r in rows),
                "assigned_driver_cost": sum(r["driver_cost_allocated"] for r in rows),
                "assigned_vehicle_cost": sum(r["vehicle_cost_allocated"] for r in rows),
                "assigned_vehicle_cost_12m": sum(
                    r["vehicle_cost_allocated_12m"] for r in rows
                ),
                "assigned_generic_cost": sum(r["generic_cost_allocated"] for r in rows),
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

    for p in by_plate:
        plate = p["vehiculo"]
        if p["drivers"] == 0 or p["driver_core_monthly"] == 0:
            warnings.append(
                f"Placa {plate}: sin registros de nomina NOO con sueldo en {period['label']}; "
                "el costo del conductor queda en $0. Revisar asignacion de centros de costo."
            )
        if p["vehicle_monthly_total"] == 0:
            warnings.append(
                f"Placa {plate}: sin costos contables de vehiculo en {period['label']}; "
                "el costo del vehiculo queda en $0."
            )
        if abs(p["driver_actual_monthly"]) < 0.01 and p["driver_core_monthly"] > 0:
            warnings.append(
                f"Placa {plate}: tiene sueldo pero la nomina total 5205xx es $0; revisar documento NOO."
            )
        if (
            p["vehicle_12m_monthly_avg"] > 0
            and p["vehicle_monthly_total"] > SPIKE_RATIO * p["vehicle_12m_monthly_avg"]
        ):
            warnings.append(
                f"Placa {plate}: costo de vehiculo del mes "
                f"{format_cop(p['vehicle_monthly_total'])} supera {SPIKE_RATIO:g}x su "
                f"promedio 12m ({format_cop(p['vehicle_12m_monthly_avg'])}); para "
                "tarifas use la base 12m."
            )
        if p["road_days_month"] > p["days_in_report"] + 0.5:
            warnings.append(
                f"Placa {plate}: {p['road_days_month']} dia(s) con peajes en el mes "
                f"y {_fmt_num(p['days_in_report'], 1)} asignado(s) a cargues del "
                "archivo; el archivo no cubre toda la operacion de la placa. El "
                "costo restante corresponde a otros viajes o reparto local."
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
                "standard_daily": standard_monthly / working_days,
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
    total_driver_actual_month = sum(p["driver_actual_monthly"] for p in by_plate)
    total_vehicle_month = sum(p["vehicle_monthly_total"] for p in by_plate)
    total_cost_real = sum(r["total_cost_real"] for r in by_cargue)
    total_cost_12m = sum(r["total_cost_12m"] for r in by_cargue)
    total_depreciation_sens = sum(r["depreciation_sensitivity"] for r in by_cargue)
    monthly_cost_real_total = sum(p["monthly_cost_real"] for p in by_plate)
    monthly_cost_12m_total = sum(p["monthly_cost_12m"] for p in by_plate)
    util_after_real = total_util_before - total_cost_real
    util_after_12m = total_util_before - total_cost_12m
    days_source_counts = {
        source: cargue_day_source.count(source)
        for source in ("viajes", "archivo", "peajes", "defecto")
    }
    summary = {
        "cargues_count": len(by_cargue),
        "plates_count": len(by_plate),
        "total_days": sum(cargue_days),
        "days_source_counts": days_source_counts,
        "working_days": working_days,
        "road_days_plates_total": sum(p["road_days_month"] for p in by_plate),
        "road_days_fleet_total": total_road_days,
        "ventas": total_ventas,
        "utilidad_antes": total_util_before,
        "rent_antes_pct": _safe_div(total_util_before, total_ventas) * 100.0,
        "flete_cobrado": total_flete,
        "prior_estimated_cost": total_prior_est,
        "total_billable_kg": total_billable_kg,
        "driver_core_monthly_total": total_driver_core_month,
        "driver_standard_monthly_total": sum(
            p["driver_standard_monthly"] for p in by_plate
        ),
        "driver_standard_daily_total": sum(
            p["driver_standard_daily"] for p in by_plate
        ),
        "driver_actual_monthly_total": total_driver_actual_month,
        "driver_actual_daily_total": total_driver_actual_month / working_days,
        "driver_actual_loading_ratio": _safe_div(
            total_driver_actual_month, total_driver_core_month
        ),
        "vehicle_monthly_total": total_vehicle_month,
        "vehicle_daily_total": sum(p["vehicle_daily_actual"] for p in by_plate),
        "vehicle_12m_monthly_avg_total": sum(
            p["vehicle_12m_monthly_avg"] for p in by_plate
        ),
        "vehicle_12m_daily_total": sum(p["vehicle_12m_daily"] for p in by_plate),
        "generic_month_total": generic_month_total,
        "generic_12m_monthly_avg": generic_12m_avg,
        "generic_monthly_plates": sum(p["generic_monthly"] for p in by_plate),
        "monthly_cost_real_total": monthly_cost_real_total,
        "monthly_cost_12m_total": monthly_cost_12m_total,
        "total_driver_cost_allocated": sum(
            r["driver_cost_allocated"] for r in by_cargue
        ),
        "total_vehicle_cost_allocated": sum(
            r["vehicle_cost_allocated"] for r in by_cargue
        ),
        "total_vehicle_cost_allocated_12m": sum(
            r["vehicle_cost_allocated_12m"] for r in by_cargue
        ),
        "total_generic_cost_allocated": sum(
            r["generic_cost_allocated"] for r in by_cargue
        ),
        "total_cost_real": total_cost_real,
        "total_cost_12m": total_cost_12m,
        "pct_ventas_real": _safe_div(total_cost_real, total_ventas) * 100.0,
        "pct_ventas_12m": _safe_div(total_cost_12m, total_ventas) * 100.0,
        "pct_ventas_prior": _safe_div(total_prior_est, total_ventas) * 100.0,
        "pct_ventas_neto_flete_real": _safe_div(
            total_cost_real - total_flete, total_ventas
        )
        * 100.0,
        "depreciation_unallocated_month": depreciation_month,
        "depreciation_sensitivity_total": total_depreciation_sens,
        "pct_ventas_real_con_depreciacion": _safe_div(
            total_cost_real + total_depreciation_sens, total_ventas
        )
        * 100.0,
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
        "tarifa_equilibrio_real_cop_t": _safe_div(
            total_cost_real, total_billable_kg / 1000.0
        ),
        "tarifa_equilibrio_12m_cop_t": _safe_div(
            total_cost_12m, total_billable_kg / 1000.0
        ),
        "delta_vs_prior_estimated": total_cost_real - total_prior_est,
    }

    if depreciation_month:
        warnings.append(
            "Depreciacion de equipo de transporte registrada fuera de la flota "
            f"({format_cop(depreciation_month)} en el mes) no se asigna por placa "
            "sin el detalle de activos. Sensibilidad repartiendola por igual entre "
            f"{len(fleet_plate_ids)} centros de flota: +"
            f"{format_cop(total_depreciation_sens)}; el costo pasaria a "
            f"{format_pct(summary['pct_ventas_real_con_depreciacion'])} de las ventas."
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
        "Dias reales por cargue/viaje, en orden de prioridad: log de viajes explicito (--trip-log, columnas Cargue o Fecha+Vehiculo y Dias); columna opcional Dias en Por_Cargue; fechas reconstruidas de los recibos de peaje (cuenta 52559501, fecha escrita en el detalle contable); si tampoco hay peajes, --days-per-cargue.",
        f"Nomina mensual J3System documento NOO: sueldo (520506), horas extras (520515) y auxilio de transporte (520527) por conductor y por centro de costo. El reporte usa el valor monetario de horas extras ya contabilizado y aplica el factor {cfg.loading_factor:g} al core.",
        "Contabilidad J3System por placa/centro de costo: combustible y lubricantes, peajes, mantenimiento, seguros/SOAT, depreciacion, impuesto de vehiculos, viajes/comidas/parqueo, cargue/descargue y otros costos de clase 5.",
        "Centro generico VEHICULOS (nomina de conductores sin placa y auxiliares + gastos comunes): se reparte entre las placas segun sus dias con peajes en el mes.",
        "Mapeo placa -> centro de costo (AdmSubCentroCosto, CentroCostoID=3). Si entra una placa nueva sin centro equivalente, el reporte falla cerrado y pide normalizar el maestro.",
        f"Dias operativos del mes: {working_days} (lunes a sabado sin festivos); el costo mensual de conductor, vehiculo y centro generico se divide por estos dias.",
        "Pendiente: detalle por activo de la depreciacion de equipo de transporte (526035, hoy registrada en administracion) o permisos SELECT sobre Veh*/Act*/Nom*; con el login BI actual esas tablas responden permiso denegado (error 229).",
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
                "days": int(period["days"]),
            },
            "days_per_cargue_default": float(days_per_cargue),
            "trip_log": str(Path(trip_log)) if trip_log else None,
            "trip_log_rows": len(trip_log_entries),
            "loading_factor": cfg.loading_factor,
            "working_days": working_days,
            "trailing_months": cfg.trailing_months,
            "trip_lookahead_days": TRIP_LOOKAHEAD_DAYS,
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
        f"**dias operativos del mes:** {meta['working_days']}; "
        f"**factor conductor:** {meta['loading_factor']:g}x; "
        f"**dias por cargue por defecto (ultimo recurso):** {meta['days_per_cargue_default']:g}.",
        "",
        "---",
        "",
        "## 1. Resumen ejecutivo",
        "",
        f"- **Costo real de transporte:** {format_cop(s['total_cost_real'])} = "
        f"**{format_pct(s['pct_ventas_real'])} de las ventas** de los cargues "
        f"(real del mes); {format_cop(s['total_cost_12m'])} = "
        f"**{format_pct(s['pct_ventas_12m'])}** con vehiculo normalizado 12m. "
        f"Estimado anterior: {format_pct(s['pct_ventas_prior'])}. Neto del flete "
        f"cobrado: {format_pct(s['pct_ventas_neto_flete_real'])}.",
        f"- **Cargues:** {s['cargues_count']} cargues de {s['plates_count']} placas; "
        f"{_fmt_num(s['total_days'], 1)} dias de viaje (fuente: "
        f"{s['days_source_counts']['viajes']} por log de viajes, "
        f"{s['days_source_counts']['archivo']} por archivo, "
        f"{s['days_source_counts']['peajes']} por peajes, "
        f"{s['days_source_counts']['defecto']} por defecto). Las placas suman "
        f"{s['road_days_plates_total']} dias con peajes en el mes.",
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
        f"- **Composicion del costo asignado:** conductor estandar "
        f"{format_cop(s['total_driver_cost_allocated'])}; vehiculo "
        f"{format_cop(s['total_vehicle_cost_allocated'])}; centro generico "
        f"VEHICULOS {format_cop(s['total_generic_cost_allocated'])} (centro "
        f"completo {format_cop(s['generic_month_total'])} en el mes).",
        f"- **Cobertura con flete cobrado:** "
        f"{format_pct(s['cobertura_real_pct'])} (real mes) / "
        f"{format_pct(s['cobertura_12m_pct'])} (12m); brecha "
        f"{format_cop(s['brecha_flete_real'])} / {format_cop(s['brecha_flete_12m'])}.",
        f"- **Utilidad despues de transporte:** {format_cop(s['utilidad_despues_real'])} "
        f"({format_pct(s['rent_despues_real_pct'])}) real mes; "
        f"{format_cop(s['utilidad_despues_12m'])} ({format_pct(s['rent_despues_12m_pct'])}) "
        f"base 12m.",
        f"- **Absorcion del costo mensual:** los cargues del archivo absorben "
        f"{format_pct(s['monthly_absorption_real_pct'])} del costo mensual de esas "
        f"placas ({format_cop(s['monthly_cost_real_total'])} / mes); el resto "
        "corresponde a viajes y reparto que no estan en el archivo.",
        f"- **Sensibilidad depreciacion:** con la depreciacion de equipo de "
        f"transporte registrada fuera de la flota "
        f"({format_cop(s['depreciation_unallocated_month'])} / mes) el costo pasaria "
        f"a {format_pct(s['pct_ventas_real_con_depreciacion'])} de las ventas.",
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
            "dias_operativos       = lunes a sabado del mes sin festivos colombianos",
            "driver_dia_est        = driver_mensual_est / dias_operativos",
            "vehicle_mes_real      = suma cuentas clase 5 del centro de costo (sin 5205xx)",
            "vehicle_dia_real      = vehicle_mes_real / dias_operativos",
            "vehicle_12m_dia       = (vehicle_12m_total / 12) / dias_operativos",
            "generico_placa        = centro VEHICULOS x dias_peaje_placa / dias_peaje_flota",
            "generico_dia          = generico_placa / dias_operativos",
            "dias_cargue           = log de viajes | Dias del archivo | peajes reconstruidos | defecto",
            "costo_cargue          = (driver_dia_est + vehicle_dia_real + generico_dia) x dias_cargue",
            "costo_cargue_12m      = (driver_dia_est + vehicle_12m_dia + generico_12m_dia) x dias_cargue",
            "pct_ventas            = costo_cargue / ventas_netas_cargue",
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
                "Generico mes",
                "Dias peaje mes",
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
                    format_cop(p["generic_monthly"]),
                    str(p["road_days_month"]),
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
                "Viaje",
                "Ventas netas",
                "Util. antes (rent.)",
                "Flete cobrado",
                "Costo real mes",
                "% ventas",
                "Costo 12m",
                "% ventas 12m",
                "% anterior",
                "Util. despues (rent.)",
                "Cubre real",
            ],
            [
                [
                    r["cargue"],
                    r["vehiculo"],
                    _fmt_num(r["dias"], 1),
                    f"{r['dias_fuente']}: {r['viaje_peajes']}".rstrip(": "),
                    format_cop(r["ventas"]),
                    f"{format_cop(r['utilidad_antes'])} ({format_pct(r['rent_antes_pct'])})",
                    format_cop(r["flete_cobrado"]),
                    format_cop(r["total_cost_real"]),
                    format_pct(r["pct_ventas_real"]),
                    format_cop(r["total_cost_12m"]),
                    format_pct(r["pct_ventas_12m"]),
                    format_pct(r["pct_ventas_prior"]),
                    f"{format_cop(r['utilidad_despues_real'])} ({format_pct(r['rent_despues_real_pct'])})",
                    format_pct(r["cobertura_real_pct"]),
                ]
                for r in by_cargue
            ],
        )
    )
    lines.extend(
        [
            "",
            f"**Total cargues:** costo real mes {format_cop(s['total_cost_real'])} "
            f"({format_pct(s['pct_ventas_real'])} de ventas); costo base 12m "
            f"{format_cop(s['total_cost_12m'])} ({format_pct(s['pct_ventas_12m'])}); "
            f"costo probable anterior (reporte de flete) "
            f"{format_cop(s['prior_estimated_cost'])} "
            f"({format_pct(s['pct_ventas_prior'])}); diferencia "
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
            f"- Dias operativos para conductor, vehiculo y centro generico: "
            f"{meta['working_days']} (lunes a sabado sin festivos).",
            "- Dias por cargue, en orden de prioridad: log de viajes explicito "
            "(`--trip-log`); columna Dias del archivo; bloque de dias consecutivos "
            "con peajes que empieza entre la fecha del cargue y "
            f"{meta['trip_lookahead_days']} dias despues, sin pasar el siguiente "
            "cargue de la misma placa; por defecto --days-per-cargue. Cargues "
            "contiguos de una placa pueden intercambiar +/-1 dia; el total por "
            "placa es robusto.",
            "- La depreciacion de equipo de transporte registrada en administracion "
            "solo se muestra como sensibilidad (sin detalle por activo).",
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
            r["dias_fuente"],
            format_cop(r["ventas"]),
            format_cop(r["flete_cobrado"]),
            format_cop(r["total_cost_real"]),
            format_pct(r["pct_ventas_real"]),
            format_cop(r["total_cost_12m"]),
            format_pct(r["pct_ventas_12m"]),
            format_pct(r["pct_ventas_prior"]),
            format_pct(r["rent_despues_real_pct"]),
            format_pct(r["cobertura_real_pct"]),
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
            format_cop(p["generic_monthly"]),
            str(p["road_days_month"]),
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
    trip_log_html = (
        f" · Log viajes: {html_lib.escape(Path(meta['trip_log']).name)} "
        f"({meta.get('trip_log_rows', 0)} filas)"
        if meta.get("trip_log")
        else ""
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
Periodo: {period['start']} a {period['end']} ({html_lib.escape(period['label'])}) · Dias operativos: {meta['working_days']} · Factor conductor: {meta['loading_factor']:g}x<br>
Fuente: {html_lib.escape(Path(meta['source_workbook']).name)} + J3System Contabilidad y Nomina{trip_log_html}
</div>
<div class="cards">
<div class="card"><div class="label">Costo transporte % ventas</div><div class="value">{format_pct(s['pct_ventas_real'])}</div><div class="sub">{format_pct(s['pct_ventas_12m'])} base 12m · anterior {format_pct(s['pct_ventas_prior'])}</div></div>
<div class="card"><div class="label">Cargues</div><div class="value">{s['cargues_count']}</div><div class="sub">{s['plates_count']} placas · {_fmt_num(s['total_days'], 1)} dias</div></div>
<div class="card"><div class="label">Ventas netas</div><div class="value">{format_cop(s['ventas'])}</div><div class="sub">Utilidad antes {format_cop(s['utilidad_antes'])} ({format_pct(s['rent_antes_pct'])})</div></div>
<div class="card"><div class="label">Flete cobrado</div><div class="value">{format_cop(s['flete_cobrado'])}</div><div class="sub">Cubre {format_pct(s['cobertura_real_pct'])} real mes</div></div>
<div class="card"><div class="label">Costo transporte real mes</div><div class="value">{format_cop(s['total_cost_real'])}</div><div class="sub">Base 12m: {format_cop(s['total_cost_12m'])}</div></div>
<div class="card"><div class="label">Utilidad despues transporte</div><div class="value">{format_cop(s['utilidad_despues_real'])}</div><div class="sub">{format_pct(s['rent_despues_real_pct'])} real mes · {format_pct(s['rent_despues_12m_pct'])} base 12m</div></div>
<div class="card"><div class="label">Absorcion mensual</div><div class="value">{format_pct(s['monthly_absorption_real_pct'])}</div><div class="sub">Costo mensual placas: {format_cop(s['monthly_cost_real_total'])} · {s['road_days_plates_total']} dias con peajes</div></div>
</div>
<section>
<h2>Entradas necesarias ademas de facturas</h2>
<ul>{inputs_html}</ul>
</section>
<section>
<h2>Resumen por placa</h2>
{_html_table(["Placa","Core nomina","x1.5 mensual","x1.5 diario","Vehiculo mes","Vehiculo dia","Vehiculo 12m dia","Generico mes","Dias peaje","Absorcion mes"], plate_rows)}
</section>
<section>
<h2>Resultado por cargue</h2>
{_html_table(["Cargue","Placa","Dias","Fuente dias","Ventas","Flete","Costo real mes","% ventas","Costo 12m","% ventas 12m","% anterior","Rent. despues","Cubre real"], cargue_rows)}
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
        ("dias_operativos", meta["working_days"]),
        ("factor_conductor", meta["loading_factor"]),
        ("trip_log", meta.get("trip_log") or ""),
        ("trip_log_rows", meta.get("trip_log_rows", 0)),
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
        ("pct_ventas_real", round(s["pct_ventas_real"], 4)),
        ("pct_ventas_12m", round(s["pct_ventas_12m"], 4)),
        ("pct_ventas_prior", round(s["pct_ventas_prior"], 4)),
        ("pct_ventas_neto_flete_real", round(s["pct_ventas_neto_flete_real"], 4)),
        (
            "pct_ventas_real_con_depreciacion",
            round(s["pct_ventas_real_con_depreciacion"], 4),
        ),
        ("generic_month_total", round(s["generic_month_total"], 2)),
        ("total_generic_cost_allocated", round(s["total_generic_cost_allocated"], 2)),
        (
            "depreciation_unallocated_month",
            round(s["depreciation_unallocated_month"], 2),
        ),
        ("road_days_plates_total", s["road_days_plates_total"]),
        ("dias_fuente_viajes", s["days_source_counts"]["viajes"]),
        ("dias_fuente_archivo", s["days_source_counts"]["archivo"]),
        ("dias_fuente_peajes", s["days_source_counts"]["peajes"]),
        ("dias_fuente_defecto", s["days_source_counts"]["defecto"]),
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
            "Dias_fuente",
            "Viaje_peajes",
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
            "Generico_costo_asignado",
            "Generico_costo_asignado_12m",
            "Costo_total_real",
            "Costo_total_12m",
            "Costo_real_%_ventas",
            "Costo_12m_%_ventas",
            "Costo_anterior_%_ventas",
            "Costo_neto_flete_%_ventas",
            "Sensibilidad_depreciacion",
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
                r["dias_fuente"],
                r["viaje_peajes"],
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
                round(r["generic_cost_allocated"], 0),
                round(r["generic_cost_allocated_12m"], 0),
                round(r["total_cost_real"], 0),
                round(r["total_cost_12m"], 0),
                round(r["pct_ventas_real"], 2),
                round(r["pct_ventas_12m"], 2),
                round(r["pct_ventas_prior"], 2),
                round(r["pct_ventas_neto_flete_real"], 2),
                round(r["depreciation_sensitivity"], 0),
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
        "Generico_mes",
        "Generico_12m_mes",
        "Dias_peaje_mes",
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
                round(p["generic_monthly"], 0),
                round(p["generic_12m_monthly"], 0),
                p["road_days_month"],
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
