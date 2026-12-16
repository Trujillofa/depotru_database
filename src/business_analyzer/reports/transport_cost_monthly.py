"""Ejecución mensual repetible del reporte de costo real de transporte."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

from business_analyzer.core import transport_cost_cli
from business_analyzer.core.paths import resolve_output_dir
from business_analyzer.reports.transport_cost_report import MONTH_NAMES_ES

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_INPUT_DIR = REPO_ROOT / "reports"
DEFAULT_FORMAT = "md,html,xlsx"


def previous_month(today: date | None = None) -> tuple[int, int]:
    """Año y mes calendario inmediatamente anterior a ``today``."""
    reference = today or date.today()
    if reference.month == 1:
        return reference.year - 1, 12
    return reference.year, reference.month - 1


def resolve_target_period(
    year: int | None = None,
    month: int | None = None,
    *,
    today: date | None = None,
) -> tuple[int, int]:
    """Resolver año/mes del reporte; sin argumentos usa el mes anterior."""
    default_year, default_month = previous_month(today)
    resolved_year = default_year if year is None else year
    resolved_month = default_month if month is None else month
    if not 1 <= resolved_month <= 12:
        raise ValueError("month debe estar entre 1 y 12")
    if resolved_year < 2000 or resolved_year > 2100:
        raise ValueError("year debe estar entre 2000 y 2100")
    return resolved_year, resolved_month


def month_slug(month: int) -> str:
    """Nombre español en minúsculas: noviembre, diciembre, …"""
    return MONTH_NAMES_ES[month].lower()


def default_freight_workbook(input_dir: str | Path, year: int, month: int) -> Path:
    """Ruta convencional del reporte de flete que alimenta el costo."""
    return Path(input_dir).expanduser() / (
        f"freight_cargue_{month_slug(month)}_{year}.xlsx"
    )


def discover_trip_log(input_dir: str | Path, year: int, month: int) -> Path | None:
    """Buscar un log de viajes convencional ``trip_log_<mes>_<año>``."""
    directory = Path(input_dir).expanduser()
    stem = f"trip_log_{month_slug(month)}_{year}"
    candidates = [
        directory / f"{stem}.xlsx",
        directory / f"{stem}.csv",
        directory / f"{stem}.tsv",
    ]
    existing = [candidate for candidate in candidates if candidate.is_file()]
    if len(existing) > 1:
        names = ", ".join(str(path) for path in existing)
        raise ValueError(
            f"Hay varios logs de viajes para el periodo ({names}); "
            "indique --trip-log explícitamente."
        )
    return existing[0] if existing else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Ejecución mensual del costo real de transporte por cargue. "
            "Por defecto procesa el mes calendario anterior y busca "
            "reports/freight_cargue_<mes>_<año>.xlsx."
        )
    )
    parser.add_argument(
        "--year",
        type=int,
        default=None,
        help="Año del reporte (default: año del mes anterior)",
    )
    parser.add_argument(
        "--month",
        type=int,
        default=None,
        help="Mes 1-12 del reporte (default: mes calendario anterior)",
    )
    parser.add_argument(
        "--freight-xlsx",
        default="",
        help=(
            "Workbook de flete ya generado; por defecto "
            "TRANSPORT_COST_FREIGHT_XLSX o reports/freight_cargue_<mes>_<año>.xlsx"
        ),
    )
    parser.add_argument(
        "--input-dir",
        default="",
        help=(
            "Carpeta de entrada para descubrir el workbook y el log de viajes "
            "(default: TRANSPORT_COST_INPUT_DIR o reports del repo)"
        ),
    )
    parser.add_argument(
        "--trip-log",
        default="",
        help=(
            "Log de viajes CSV/TSV/XLSX; si se omite se busca "
            "trip_log_<mes>_<año> en --input-dir"
        ),
    )
    parser.add_argument(
        "--no-trip-log",
        action="store_true",
        help="No usar log de viajes (ni automático ni por variable de entorno)",
    )
    parser.add_argument(
        "--output-dir",
        default="",
        help=(
            "Carpeta de salida (default: TRANSPORT_COST_OUTPUT_DIR o "
            "$OUTPUT_DIR/transport_cost; OUTPUT_DIR default ~/business_reports)"
        ),
    )
    parser.add_argument(
        "--prefix",
        default="",
        help="Prefijo de archivos (default: transport_cost_cargue_<mes>_<año>)",
    )
    parser.add_argument(
        "--format",
        default=DEFAULT_FORMAT,
        help=f"Formatos separados por coma (default {DEFAULT_FORMAT})",
    )
    parser.add_argument(
        "--days-per-cargue",
        type=float,
        default=1.0,
        help="Días por defecto si no hay log, Dias en el workbook ni peajes (default 1)",
    )
    parser.add_argument(
        "--working-days",
        type=int,
        default=None,
        help="Días operativos del mes (default: lunes a sábado sin festivos)",
    )
    parser.add_argument(
        "--loading-factor",
        type=float,
        default=1.5,
        help="Factor sobre el core de nómina del conductor (default 1.5)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Imprimir el reporte completo en JSON a stdout",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validar el workbook y el log de viajes sin consultar J3System",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        year, month = resolve_target_period(args.year, args.month)
    except ValueError as exc:
        parser.error(str(exc))
        return 2

    input_dir_raw = (
        args.input_dir
        or os.getenv("TRANSPORT_COST_INPUT_DIR")
        or str(DEFAULT_INPUT_DIR)
    )
    input_dir = Path(input_dir_raw).expanduser()
    freight_raw = (
        args.freight_xlsx
        or os.getenv("TRANSPORT_COST_FREIGHT_XLSX")
        or str(default_freight_workbook(input_dir, year, month))
    )
    freight_xlsx = Path(freight_raw).expanduser()
    if not freight_xlsx.is_file():
        slug = month_slug(month)
        print(
            f"No existe el reporte de flete {freight_xlsx}. "
            "Genere primero el reporte de flete del mes con "
            "depotru-freight-analysis (por ejemplo --xlsx-cargue ... --format xlsx "
            f"--prefix freight_cargue_{slug}_{year}) o indique --freight-xlsx.",
            file=sys.stderr,
        )
        return 2

    trip_log: Path | None = None
    try:
        if not args.no_trip_log:
            trip_log_raw = args.trip_log or os.getenv("TRANSPORT_COST_TRIP_LOG") or ""
            if trip_log_raw:
                trip_log = Path(trip_log_raw).expanduser()
            else:
                trip_log = discover_trip_log(input_dir, year, month)
    except ValueError as exc:
        parser.error(str(exc))
    if trip_log is not None and not trip_log.is_file():
        print(f"No existe el log de viajes: {trip_log}", file=sys.stderr)
        return 2

    output_raw = (
        args.output_dir
        or os.getenv("TRANSPORT_COST_OUTPUT_DIR")
        or str(resolve_output_dir() / "transport_cost")
    )
    output_dir = Path(output_raw).expanduser()
    prefix = args.prefix or f"transport_cost_cargue_{month_slug(month)}_{year}"

    cli_args = [
        "--freight-xlsx",
        str(freight_xlsx),
        "--output-dir",
        str(output_dir),
        "--prefix",
        prefix,
        "--format",
        args.format,
        "--days-per-cargue",
        str(args.days_per_cargue),
        "--loading-factor",
        str(args.loading_factor),
    ]
    if args.working_days is not None:
        cli_args.extend(["--working-days", str(args.working_days)])
    if trip_log is not None:
        cli_args.extend(["--trip-log", str(trip_log)])
    if args.json:
        cli_args.append("--json")
    if args.dry_run:
        cli_args.append("--dry-run")
    return transport_cost_cli.main(cli_args)
