"""CLI de costo operativo real de transporte por cargue."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from business_analyzer.reports.transport_cost_report import (
    TransportCostConfig,
    export_xlsx,
    load_freight_cargues,
    render_html,
    render_markdown,
    run_transport_cost_report,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Costo operativo real por cargue: nómina de conductores (core x 1.5) "
            "+ costos contables del vehículo (combustible, peajes, mantenimiento, etc.)"
        )
    )
    parser.add_argument(
        "--freight-xlsx",
        required=True,
        help="Reporte de flete existente en Excel con hoja Por_Cargue",
    )
    parser.add_argument(
        "--days-per-cargue",
        type=float,
        default=1.0,
        help="Días por cargue cuando la hoja Por_Cargue no trae columna Dias (default 1)",
    )
    parser.add_argument(
        "--allocation-mode",
        choices=("daily", "monthly"),
        default="daily",
        help=(
            "daily: mensual/30 x dias del cargue; "
            "monthly: absorber 100%% del costo mensual entre los cargues de la placa"
        ),
    )
    parser.add_argument(
        "--loading-factor",
        type=float,
        default=1.5,
        help="Factor de ajuste sobre el core de nómina del conductor (default 1.5)",
    )
    parser.add_argument(
        "--output-dir",
        default=str(REPO_ROOT / "reports"),
        help="Carpeta de salida para .md, .html y .xlsx",
    )
    parser.add_argument(
        "--prefix",
        default="",
        help="Prefijo de nombre de archivo (default transport_cost_<stem>)",
    )
    parser.add_argument(
        "--format",
        default="md,html",
        help="Formatos separados por coma: md,html,xlsx (default md,html)",
    )
    parser.add_argument("--xlsx", action="store_true", help="Exportar también .xlsx")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Imprimir el reporte completo en JSON a stdout",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validar el Excel de flete sin consultar J3System",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.dry_run:
        cargues = load_freight_cargues(args.freight_xlsx)
        preview = {
            "mode": "dry_run",
            "freight_xlsx": str(Path(args.freight_xlsx)),
            "cargues_count": len(cargues),
            "plates": sorted({c.vehiculo for c in cargues}),
            "period": sorted(
                {f"{c.fecha.year:04d}-{c.fecha.month:02d}" for c in cargues}
            ),
            "total_ventas": sum(c.ventas for c in cargues),
            "total_flete_cobrado": sum(c.flete_cobrado for c in cargues),
            "allocation_mode": args.allocation_mode,
            "loading_factor": args.loading_factor,
        }
        print(json.dumps(preview, indent=2, ensure_ascii=False))
        return 0

    cfg = TransportCostConfig(
        loading_factor=args.loading_factor,
    )
    report = run_transport_cost_report(
        args.freight_xlsx,
        days_per_cargue=args.days_per_cargue,
        allocation_mode=args.allocation_mode,
        config=cfg,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
        return 0

    formats = {f.strip().lower() for f in args.format.split(",") if f.strip()}
    if args.xlsx:
        formats.add("xlsx")
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = args.prefix or f"transport_cost_{Path(args.freight_xlsx).stem}"

    written: list[Path] = []
    if "md" in formats or "markdown" in formats:
        md_path = out_dir / f"{stem}.md"
        md_path.write_text(render_markdown(report), encoding="utf-8")
        written.append(md_path)
    if "html" in formats:
        html_path = out_dir / f"{stem}.html"
        html_path.write_text(render_html(report), encoding="utf-8")
        written.append(html_path)
    if "xlsx" in formats:
        xlsx_path = out_dir / f"{stem}.xlsx"
        export_xlsx(report, xlsx_path)
        written.append(xlsx_path)
    for path in written:
        print(f"Generado: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
