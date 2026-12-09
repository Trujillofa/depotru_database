"""CLI for reusable freight & profitability analysis."""

from __future__ import annotations

import argparse
import json
import re
from datetime import date
from pathlib import Path
from typing import Sequence

from business_analyzer.reports.freight_analysis import (
    FreightInputSpec,
    export_xlsx,
    parse_cargue_workbook,
    render_html,
    render_markdown,
    run_freight_analysis,
)
from business_analyzer.reports.freight_config import (
    get_default_config,
    load_freight_config,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def parse_invoice_list(
    raw_values: Sequence[str] | None, invoices_file: str | None
) -> list[int]:
    """Parse comma/space-separated invoice numbers and optional file lines."""
    docs: list[int] = []
    if raw_values:
        for item in raw_values:
            for token in re.split(r"[\s,;]+", item.strip()):
                if token:
                    docs.append(int(token))
    if invoices_file:
        text = Path(invoices_file).read_text(encoding="utf-8")
        for token in re.split(r"[\s,;]+", text.strip()):
            if token and token.isdigit():
                docs.append(int(token))
    return sorted(set(docs))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Reporte estandar de flete, peso facturable y rentabilidad "
            "(SmartBusiness + J3System, solo lectura)"
        )
    )
    parser.add_argument(
        "--xlsx-cargue",
        default="",
        help="Ruta a un Excel de cargue/despachos (ej. CARGUE DEL MES DE NOVIEMBRE.xlsx)",
    )
    parser.add_argument(
        "--sheet",
        default="",
        help="Nombre de la hoja en el Excel (por defecto la primera hoja)",
    )
    parser.add_argument(
        "--invoices",
        nargs="*",
        default=None,
        help="Lista de numeros de factura (separados por espacio o coma)",
    )
    parser.add_argument(
        "--invoices-file",
        default="",
        help="Archivo de texto con numeros de factura",
    )
    parser.add_argument("--vendedor", default="", help="Codigo de vendedor (ej. 095)")
    parser.add_argument("--date-from", default="", help="Fecha inicial YYYY-MM-DD")
    parser.add_argument("--date-to", default="", help="Fecha final YYYY-MM-DD")
    parser.add_argument(
        "--min-invoice-date",
        default="2026-01-01",
        help="Fecha minima para cruzar numeros de factura (evita colisiones historicas)",
    )
    parser.add_argument("--cliente", default="", help="NIT/identificacion del cliente")
    parser.add_argument("--ciudad", default="", help="Filtrar por ciudad")
    parser.add_argument(
        "--doc-code",
        default="FED",
        help="Codigo de documento comercial (por defecto FED; vacio = todos los no excluidos)",
    )
    parser.add_argument(
        "--expand-baskets",
        action="store_true",
        help="Incluir facturas hermanas del mismo cliente+dia presentes en BD",
    )
    parser.add_argument(
        "--no-pipe-volumetric",
        action="store_true",
        help="Desactivar cubicaje automatico para tuberia hueca >= 100 mm",
    )
    parser.add_argument(
        "--config",
        default="",
        help="Ruta a archivo JSON/YAML con tarifas y reglas volumetricas personalizadas",
    )
    parser.add_argument(
        "--title",
        default="",
        help="Titulo personalizado para el reporte",
    )
    parser.add_argument(
        "--output-dir",
        default=str(REPO_ROOT / "reports"),
        help="Carpeta de salida para .md, .html y .xlsx",
    )
    parser.add_argument(
        "--prefix",
        default="",
        help="Prefijo de nombre de archivo (ej. freight_cargue_noviembre_2026)",
    )
    parser.add_argument(
        "--format",
        default="md,html",
        help="Formatos separados por coma: md,html,xlsx (por defecto md,html)",
    )
    parser.add_argument("--xlsx", action="store_true", help="Exportar tambien .xlsx")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Imprimir resumen completo en JSON a stdout",
    )
    parser.add_argument(
        "--dump-default-config",
        action="store_true",
        help="Imprimir la configuracion base de tarifas/reglas en JSON y salir",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validar entradas/Excel y configuracion sin consultar la base de datos",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.dump_default_config:
        print(json.dumps(get_default_config().to_dict(), indent=2, ensure_ascii=False))
        return 0

    cfg = load_freight_config(args.config or None)
    if args.no_pipe_volumetric:
        from dataclasses import replace

        cfg = replace(
            cfg,
            volumetric=replace(cfg.volumetric, pipe_volumetric_enabled=False),
        )

    invoice_numbers = parse_invoice_list(args.invoices, args.invoices_file or None)
    has_filter = bool(
        args.xlsx_cargue
        or invoice_numbers
        or args.vendedor
        or args.date_from
        or args.date_to
        or args.cliente
        or args.ciudad
    )
    if not has_filter:
        parser.error(
            "Debe indicar --xlsx-cargue, --invoices/--invoices-file o al menos un filtro (--vendedor/--date-from/--cliente)."
        )

    if args.dry_run:
        preview: dict[str, object] = {
            "mode": "dry_run",
            "xlsx_cargue": args.xlsx_cargue or None,
            "invoice_numbers_count": len(invoice_numbers),
            "filters": {
                "vendedor": args.vendedor or None,
                "date_from": args.date_from or None,
                "date_to": args.date_to or None,
                "cliente": args.cliente or None,
                "ciudad": args.ciudad or None,
                "doc_code": args.doc_code or None,
            },
            "tariffs_loaded": [t.key for t in cfg.tariffs],
        }
        if args.xlsx_cargue:
            wb = parse_cargue_workbook(args.xlsx_cargue, sheet_name=args.sheet or None)
            preview["workbook_summary"] = {
                "sheet_name": wb.sheet_name,
                "layout": wb.layout,
                "cargues_count": len(wb.cargues),
                "total_row_entries": wb.total_row_entries,
                "unique_doc_numbers_count": len(wb.unique_doc_numbers),
                "repeated_docs_count": len(wb.repeated_docs),
            }
        print(json.dumps(preview, indent=2, ensure_ascii=False))
        return 0

    default_title = (
        f"Analisis de flete y rentabilidad — {Path(args.xlsx_cargue).stem}"
        if args.xlsx_cargue
        else "Analisis de flete y rentabilidad por despachos"
    )
    spec = FreightInputSpec(
        xlsx_path=args.xlsx_cargue or None,
        sheet_name=args.sheet or None,
        invoice_numbers=invoice_numbers,
        vendedor_codigo=args.vendedor or None,
        date_from=args.date_from or None,
        date_to=args.date_to or None,
        cliente_ident=args.cliente or None,
        ciudad=args.ciudad or None,
        doc_code=args.doc_code or None,
        expand_same_day_baskets=args.expand_baskets,
        min_invoice_date=args.min_invoice_date,
        title=args.title or default_title,
    )

    report = run_freight_analysis(spec, cfg)

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
        return 0

    formats = {f.strip().lower() for f in args.format.split(",") if f.strip()}
    if args.xlsx:
        formats.add("xlsx")

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = args.prefix or f"freight_analysis_{date.today().isoformat()}"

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

    for p in written:
        print(f"Generado: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
