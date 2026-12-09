"""Reusable freight & profitability analysis over SmartBusiness and J3System.

Supports input from:
1. A cargue / dispatch Excel workbook (block format like ``CARGUE DEL MES DE NOVIEMBRE.xlsx``
   or a flat tabular dispatch spreadsheet),
2. An explicit list of invoice numbers, or
3. Database filters (vendedor, date range, customer, or city).

Outputs plain-language Colombian Spanish reports in Markdown, self-contained HTML,
JSON, and optional multi-sheet Excel (``.xlsx``). All database queries are strictly
read-only, parameterized with ``%s``, and enforce canonical excluded document codes.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from business_analyzer.core.db_factory import get_database
from business_analyzer.reports.freight_config import (
    DestinationTariff,
    FreightAnalysisConfig,
    VolumetricConfig,
    get_default_config,
    normalize_place_name,
)
from depotru_kernel.documents import (
    CANONICAL_EXCLUDED_DOCUMENT_CODES,
    excluded_document_sql_in_list,
)
from depotru_kernel.money import format_cop, format_pct


def fmt_cop(value: float | int | None, *, decimals: int = 0) -> str:
    """Format COP cleanly with leading minus sign when negative."""
    if value is None:
        return "-"
    num = float(value)
    if num < 0:
        return "-" + format_cop(abs(num), decimals=decimals)
    return format_cop(num, decimals=decimals)


def fmt_pct(value: float | int | None, decimals: int = 2) -> str:
    """Format percentage using kernel comma-decimal convention."""
    return format_pct(value, decimals=decimals)


LITERS_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:LTS?|LTR|LITROS?)\b",
    re.IGNORECASE,
)
PIPE_MM_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*MM\b", re.IGNORECASE)
PIPE_INCH_RE = re.compile(r'(\d+(?:/\d+)?)\s*"', re.IGNORECASE)
MINUS_KG_RE = re.compile(r"-\s*(\d+(?:[.,]\d+)?)\s*(?:TON|KG)?", re.IGNORECASE)


def fmt_num(value: float | int | None, decimals: int = 2) -> str:
    """Format number in Colombian style (thousands ``.``, decimal ``,``)."""
    if value is None:
        return "-"
    num = float(value)
    if decimals <= 0:
        return f"{int(round(num)):,}".replace(",", ".")
    raw = f"{num:,.{decimals}f}"
    return raw.replace(",", "X").replace(".", ",").replace("X", ".")


def safe_div(numerator: float, denominator: float) -> float:
    """Return ``numerator / denominator`` or ``0.0`` when denominator is zero."""
    return numerator / denominator if denominator else 0.0


def pearson_corr(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Compute Pearson correlation coefficient or ``None`` if degenerate."""
    n = len(xs)
    if n < 3 or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0.0 or dy == 0.0:
        return None
    return num / (dx * dy)


# ---------------------------------------------------------------------------
# Input / Excel parsing structures
# ---------------------------------------------------------------------------


@dataclass
class CargueEntry:
    """Single row inside an Excel dispatch block."""

    cargue_idx: int
    row_number: int
    doc_number: int
    raw_sheet_kg: float | None
    effective_sheet_kg: float
    flag: str = ""
    note: str = ""
    is_internal_transfer_hint: bool = False


@dataclass
class CargueBlock:
    """One truck dispatch (cargue) in the workbook."""

    idx: int
    label: str
    dispatch_date: str
    vehicle: str
    sheet_total_kg: float | None = None
    footer_note: str = ""
    entries: list[CargueEntry] = field(default_factory=list)


@dataclass
class ExcelWorkbookSummary:
    """Parsed structure of a dispatch Excel workbook."""

    file_path: str
    sheet_name: str
    title_lines: list[str]
    layout: str
    cargues: list[CargueBlock]
    total_row_entries: int
    unique_doc_numbers: list[int]
    repeated_docs: dict[int, list[dict[str, Any]]]


def _parse_numeric_cell(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).strip()
    if not text:
        return None
    text = text.replace(".", "").replace(",", ".") if "," in text else text
    try:
        return float(text)
    except ValueError:
        return None


def _parse_doc_number(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        num = int(round(float(val)))
        return num if num > 0 else None
    text = re.sub(r"[^\d]", "", str(val).strip())
    return int(text) if text else None


def _format_date_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    return str(val).strip()[:10]


def _extract_effective_kg(raw_kg: float | None, col7: str) -> float:
    if raw_kg is None:
        return 0.0
    eff = float(raw_kg)
    if col7:
        m = MINUS_KG_RE.search(col7)
        if m:
            deduction = float(m.group(1).replace(",", "."))
            # Sheet records values like "-4256 TON" when deducting 4.256 kg
            if deduction > 0 and deduction <= eff:
                eff = max(0.0, eff - deduction)
    return eff


def parse_cargue_workbook(
    xlsx_path: str | Path,
    *,
    sheet_name: str | None = None,
) -> ExcelWorkbookSummary:
    """Read dispatch workbook read-only, supporting block cargue or flat layouts."""
    path = Path(xlsx_path)
    wb = openpyxl.load_workbook(path, data_only=True, read_only=False)
    try:
        chosen_sheet = sheet_name or wb.sheetnames[0]
        ws = wb[chosen_sheet]

        # Detect whether this uses Depotru block layout ("FECHA DEL CARGUE")
        has_block_headers = False
        title_lines: list[str] = []
        for r in range(1, min(ws.max_row, 25) + 1):
            row_vals = [
                ws.cell(r, c).value for c in range(1, min(ws.max_column, 12) + 1)
            ]
            joined = " ".join(str(v).strip() for v in row_vals if v is not None)
            if "FECHA DEL CARGUE" in joined.upper():
                has_block_headers = True
                break
            if joined and len(title_lines) < 5:
                title_lines.append(joined)

        cargues: list[CargueBlock] = []
        if has_block_headers:
            cargues = _parse_block_cargues(ws)
            layout = "bloques_cargue"
        else:
            cargues = _parse_flat_cargues(ws)
            layout = "tabla_plana"

        all_entries = [e for cg in cargues for e in cg.entries]
        by_doc: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for cg in cargues:
            for e in cg.entries:
                by_doc[e.doc_number].append(
                    {
                        "cargue": cg.label,
                        "fecha": cg.dispatch_date,
                        "vehiculo": cg.vehicle,
                        "raw_kg": e.raw_sheet_kg,
                        "eff_kg": e.effective_sheet_kg,
                        "flag": e.flag,
                        "note": e.note,
                    }
                )
        repeated = {d: occ for d, occ in by_doc.items() if len(occ) > 1}
        unique_docs = sorted(by_doc.keys())

        return ExcelWorkbookSummary(
            file_path=str(path),
            sheet_name=chosen_sheet,
            title_lines=title_lines,
            layout=layout,
            cargues=cargues,
            total_row_entries=len(all_entries),
            unique_doc_numbers=unique_docs,
            repeated_docs=repeated,
        )
    finally:
        wb.close()


def _parse_block_cargues(ws: Any) -> list[CargueBlock]:
    cargues: list[CargueBlock] = []
    cur: CargueBlock | None = None
    header_cols: dict[str, int] = {}

    for r in range(1, ws.max_row + 1):
        vals = {c: ws.cell(r, c).value for c in range(1, min(ws.max_column, 14) + 1)}
        row_text = {c: str(v).strip().upper() for c, v in vals.items() if v is not None}
        if any("FECHA DEL CARGUE" in t for t in row_text.values()):
            if cur is not None and cur.entries:
                cargues.append(cur)
            header_cols = {}
            for c, t in row_text.items():
                if "FECHA" in t:
                    header_cols["fecha"] = c
                elif "FACTURA" in t:
                    header_cols["factura"] = c
                elif "TONELADA" in t or "PESO" in t or "KG" in t:
                    header_cols["peso"] = c
                elif "VEHICULO" in t or "PLACA" in t:
                    header_cols["vehiculo"] = c
            idx = len(cargues) + 1
            cur = CargueBlock(
                idx=idx,
                label=f"C{idx:02d}",
                dispatch_date="",
                vehicle="",
            )
            continue

        if cur is None:
            continue

        c_fecha = header_cols.get("fecha", 3)
        c_fact = header_cols.get("factura", 4)
        c_peso = header_cols.get("peso", 5)
        c_veh = header_cols.get("vehiculo", 6)

        doc_num = _parse_doc_number(vals.get(c_fact))
        peso_num = _parse_numeric_cell(vals.get(c_peso))

        # Subtotal / end of block row
        if doc_num is None and peso_num is not None:
            cur.sheet_total_kg = peso_num
            footer_parts = [
                str(vals.get(c)).strip()
                for c in range(c_veh, min(ws.max_column, 12) + 1)
                if vals.get(c) is not None
            ]
            cur.footer_note = " | ".join(footer_parts)
            if cur.entries:
                cargues.append(cur)
            cur = None
            continue

        if doc_num is not None:
            if not cur.dispatch_date and vals.get(c_fecha) is not None:
                cur.dispatch_date = _format_date_cell(vals.get(c_fecha))
            if not cur.vehicle and vals.get(c_veh) is not None:
                cur.vehicle = str(vals.get(c_veh)).strip()

            col_g = str(vals.get(c_veh + 1) or "").strip()
            col_h = str(vals.get(c_veh + 2) or "").strip()
            col_i = str(vals.get(c_veh + 3) or "").strip()
            note_parts = [p for p in (col_h, col_i) if p]
            note = " · ".join(note_parts)
            eff_kg = _extract_effective_kg(peso_num, col_g)
            cur.entries.append(
                CargueEntry(
                    cargue_idx=cur.idx,
                    row_number=r,
                    doc_number=doc_num,
                    raw_sheet_kg=peso_num,
                    effective_sheet_kg=eff_kg,
                    flag=col_g,
                    note=note,
                    is_internal_transfer_hint="SIKA" in col_g.upper(),
                )
            )

    if cur is not None and cur.entries:
        cargues.append(cur)

    for cg in cargues:
        dt = cg.dispatch_date or "Sin fecha"
        veh = cg.vehicle or "Sin placa"
        cg.label = f"C{cg.idx:02d} ({dt} · {veh})"
    return cargues


def _parse_flat_cargues(ws: Any) -> list[CargueBlock]:
    header_row = 1
    col_map: dict[str, int] = {}
    for r in range(1, min(ws.max_row, 10) + 1):
        cand: dict[str, int] = {}
        for c in range(1, min(ws.max_column, 20) + 1):
            val = normalize_place_name(ws.cell(r, c).value)
            if val in {"FACTURA", "FACTURAS", "DOCUMENTO", "NUMERODOCUMENTO", "DOC"}:
                cand["factura"] = c
            elif val in {"CARGUE", "VIAJE", "LOTE", "GRUPO", "DESPACHO"}:
                cand["cargue"] = c
            elif val in {"FECHA", "FECHA CARGUE", "FECHA DEL CARGUE"}:
                cand["fecha"] = c
            elif val in {"VEHICULO", "PLACA", "CAMION"}:
                cand["vehiculo"] = c
            elif val in {"KG", "PESO", "TONELADAS", "PESO KG"}:
                cand["peso"] = c
            elif val in {"NOTA", "OBSERVACION", "OBSERVACIONES"}:
                cand["nota"] = c
        if "factura" in cand:
            header_row = r
            col_map = cand
            break

    if "factura" not in col_map:
        raise ValueError(
            "No se encontro columna de facturas ni encabezados 'FECHA DEL CARGUE' en el Excel."
        )

    blocks_map: dict[str, CargueBlock] = {}
    for r in range(header_row + 1, ws.max_row + 1):
        doc_num = _parse_doc_number(ws.cell(r, col_map["factura"]).value)
        if doc_num is None:
            continue
        dt = (
            _format_date_cell(ws.cell(r, col_map["fecha"]).value)
            if "fecha" in col_map
            else ""
        )
        veh = (
            str(ws.cell(r, col_map["vehiculo"]).value or "").strip()
            if "vehiculo" in col_map
            else ""
        )
        grp_val = (
            str(ws.cell(r, col_map["cargue"]).value or "").strip()
            if "cargue" in col_map
            else ""
        )
        key = grp_val or f"{dt}|{veh}" or "UNICO"
        if key not in blocks_map:
            idx = len(blocks_map) + 1
            blocks_map[key] = CargueBlock(
                idx=idx,
                label=grp_val
                or f"C{idx:02d} ({dt or 'Sin fecha'} · {veh or 'Sin placa'})",
                dispatch_date=dt,
                vehicle=veh,
            )
        cg = blocks_map[key]
        kg_val = (
            _parse_numeric_cell(ws.cell(r, col_map["peso"]).value)
            if "peso" in col_map
            else None
        )
        note_val = (
            str(ws.cell(r, col_map["nota"]).value or "").strip()
            if "nota" in col_map
            else ""
        )
        cg.entries.append(
            CargueEntry(
                cargue_idx=cg.idx,
                row_number=r,
                doc_number=doc_num,
                raw_sheet_kg=kg_val,
                effective_sheet_kg=float(kg_val or 0.0),
                note=note_val,
            )
        )
    return list(blocks_map.values())


# ---------------------------------------------------------------------------
# Volumetric & tariff calculations (pure, unit-testable functions)
# ---------------------------------------------------------------------------


def parse_tank_liters(product_name: str, cfg: VolumetricConfig) -> float | None:
    """Extract capacity in liters for tank/container SKUs only (excludes wheelbarrows)."""
    upper = (product_name or "").upper()
    if any(ex in upper for ex in cfg.tank_exclude_keywords):
        return None
    if not any(kw in upper for kw in cfg.tank_keywords):
        return None
    match = LITERS_RE.search(upper)
    if not match:
        return None
    liters = float(match.group(1).replace(",", "."))
    return liters if liters > 0 else None


def compute_tank_volumetric_kg(
    liters: float,
    qty: float,
    cfg: VolumetricConfig,
) -> float:
    """Compute billable volumetric kg for loose or nested conical/bajito tanks."""
    if liters <= 0 or qty <= 0:
        return 0.0
    one_kg = liters * (cfg.tank_space_factor * cfg.density_kg_per_m3 / 1000.0)
    n_int = int(round(qty))
    if qty <= 1.0 or abs(qty - n_int) > 1e-6:
        return one_kg * qty
    max_stack = max(1, cfg.tank_max_stack)
    full_stacks, rem = divmod(n_int, max_stack)
    total = full_stacks * one_kg * (1.0 + (max_stack - 1) * cfg.tank_nesting_increment)
    if rem > 0:
        total += one_kg * (1.0 + (rem - 1) * cfg.tank_nesting_increment)
    return total


def compute_bulky_unit_volumetric_kg(
    product_name: str,
    qty: float,
    cfg: VolumetricConfig,
) -> tuple[float, str]:
    """Return fixed per-unit volumetric kg for sanitarios, wheelbarrows, and PVC ceiling."""
    if qty <= 0:
        return 0.0, ""
    upper = (product_name or "").upper()
    for keyword, rule in cfg.bulky_unit_rules.items():
        if keyword not in upper:
            continue
        excludes = rule.get("exclude", ())
        if any(ex in upper for ex in excludes):
            continue
        kg_per_unit = float(rule["kg_per_unit"])
        return kg_per_unit * qty, str(rule.get("label", keyword))
    return 0.0, ""


def compute_pipe_volumetric_kg(
    product_name: str,
    qty: float,
    cfg: VolumetricConfig,
) -> float:
    """Compute volumetric kg for large hollow plastic/sewer pipes (>= min diameter)."""
    if not cfg.pipe_volumetric_enabled or qty <= 0:
        return 0.0
    upper = (product_name or "").upper()
    if not any(kw in upper for kw in cfg.pipe_keywords):
        return 0.0

    diam_mm: float | None = None
    m_mm = PIPE_MM_RE.search(upper)
    if m_mm:
        diam_mm = float(m_mm.group(1).replace(",", "."))
    else:
        m_in = PIPE_INCH_RE.search(upper)
        if m_in:
            token = m_in.group(1)
            if "/" in token:
                num_s, den_s = token.split("/", 1)
                inches = float(num_s) / float(den_s)
            else:
                inches = float(token)
            diam_mm = inches * 25.4

    if diam_mm is None or diam_mm < cfg.pipe_min_diameter_mm:
        return 0.0
    d_m = diam_mm / 1000.0
    m3_per_unit = (d_m * d_m) * cfg.pipe_default_length_m
    return m3_per_unit * cfg.density_kg_per_m3 * qty


def compute_sku_basket_billable_kg(
    product_name: str,
    qty: float,
    physical_kg: float,
    cfg: VolumetricConfig,
) -> tuple[float, str]:
    """Return ``(billable_kg, method_label)`` taking max of physical and volumetric."""
    tank_liters = parse_tank_liters(product_name, cfg)
    tank_vol = compute_tank_volumetric_kg(tank_liters, qty, cfg) if tank_liters else 0.0
    bulky_vol, bulky_label = compute_bulky_unit_volumetric_kg(product_name, qty, cfg)
    pipe_vol = compute_pipe_volumetric_kg(product_name, qty, cfg)

    best_vol = max(tank_vol, bulky_vol, pipe_vol)
    if best_vol <= physical_kg + 1e-6:
        return physical_kg, "Peso real (bascula)"

    if tank_vol >= bulky_vol and tank_vol >= pipe_vol:
        mode = "arrume sin tapa" if qty > 1 else "suelto"
        return tank_vol, f"Tanque por litros ({mode})"
    if bulky_vol >= pipe_vol:
        return bulky_vol, bulky_label or "Voluminoso unidad"
    return pipe_vol, "Tuberia gran diametro"


def has_long_item_name(product_name: str, cfg: VolumetricConfig) -> bool:
    """Return True if SKU matches long structural/pipe length patterns (>= 6 m)."""
    upper = (product_name or "").upper()
    return any(pat in upper for pat in cfg.long_item_patterns)


def resolve_destination_tariff(
    ciudad: str | None,
    departamento: str | None,
    cfg: FreightAnalysisConfig,
    *,
    is_caqueta_cargue_context: bool = False,
) -> tuple[DestinationTariff, str, str]:
    """Resolve city/department to a tariff tier without inventing unmapped rates.

    Returns ``(tariff, status_code, status_note)``.
    """
    norm_city = normalize_place_name(ciudad)
    norm_dept = normalize_place_name(departamento)

    for tariff in cfg.tariffs:
        for alias in tariff.aliases:
            if norm_city == normalize_place_name(alias):
                if tariff.key == "NEIVA" and is_caqueta_cargue_context:
                    return (
                        tariff,
                        "ciudad_fiscal_neiva_en_cargue",
                        "Ciudad fiscal Neiva dentro de cargue Caqueta: tarifa base $45k/t (confirmar entrega real)",
                    )
                return tariff, "tarifa_oficial", "Tarifa oficial de tabla"

    if norm_dept == "HUILA" and norm_city != "NEIVA":
        for tariff in cfg.tariffs:
            if tariff.key == "RESTO_HUILA":
                return (
                    tariff,
                    "tarifa_oficial",
                    "Resto del Huila (tabla oficial)",
                )

    note = (
        f"Sin tarifa propia en tabla base ({ciudad or 'Sin ciudad'}) — "
        f"piso conservador {cfg.fallback_tariff.label} "
        f"({fmt_cop(cfg.fallback_tariff.recommended_cop_per_ton)}/t)"
    )
    return cfg.fallback_tariff, "sin_tarifa_piso_conservador", note


# ---------------------------------------------------------------------------
# Database query & reconciliation layer (READ-ONLY, %s parameterized)
# ---------------------------------------------------------------------------


@dataclass
class FreightInputSpec:
    """Parameterizes which invoices / cargues are pulled from the databases."""

    xlsx_path: str | None = None
    sheet_name: str | None = None
    invoice_numbers: list[int] = field(default_factory=list)
    vendedor_codigo: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    cliente_ident: str | None = None
    ciudad: str | None = None
    doc_code: str | None = "FED"
    expand_same_day_baskets: bool = False
    min_invoice_date: str = "2026-01-01"
    title: str = "Analisis de flete y rentabilidad por cargue / despacho"


def _chunks(items: Sequence[Any], size: int = 200) -> Iterable[list[Any]]:
    for i in range(0, len(items), size):
        yield list(items[i : i + size])


def _is_freight_line(
    art_code: str,
    art_name: str,
    cfg: FreightAnalysisConfig,
) -> bool:
    code = (art_code or "").strip()
    upper = (art_name or "").upper()
    return any(code.startswith(p) for p in cfg.benchmark.freight_sku_prefixes) or any(
        kw in upper for kw in cfg.benchmark.freight_name_keywords
    )


def _fetch_sb_lines_by_docs(
    db_sb: Any,
    doc_numbers: Sequence[int],
    *,
    min_date: str,
    doc_code: str | None,
) -> list[dict[str, Any]]:
    if not doc_numbers:
        return []
    excluded_sql = excluded_document_sql_in_list()
    rows: list[dict[str, Any]] = []
    for batch in _chunks(list(doc_numbers), 200):
        placeholders = ", ".join(["%s"] * len(batch))
        params: list[Any] = list(batch)
        extra_clauses = [f"DocumentosCodigo NOT IN ({excluded_sql})"]
        if doc_code:
            extra_clauses.append("DocumentosCodigo = %s")
            params.append(doc_code)
        if min_date:
            extra_clauses.append("Fecha >= %s")
            params.append(min_date)
        where_extra = " AND ".join(extra_clauses)
        sql = f"""
SELECT DocumentosCodigo, NumeroDocumento, CONVERT(varchar(10), Fecha, 23) AS fecha,
       TercerosIdentificacion, TercerosNombres,
       COALESCE(departamento, '') AS departamento,
       COALESCE(ciudad, '') AS ciudad,
       COALESCE(vendedor_codigo, '') AS vendedor_codigo,
       COALESCE(VendedorAsignado, '') AS VendedorAsignado,
       ArticulosID, ArticulosCodigo, ArticulosNombre,
       COALESCE(categoria, '') AS categoria,
       COALESCE(subcategoria, '') AS subcategoria,
       Cantidad, TotalSinIva, ValorCosto
FROM banco_datos
WHERE NumeroDocumento IN ({placeholders}) AND {where_extra}
"""
        rows.extend(db_sb.execute_query(sql, tuple(params)))
    return rows


def _fetch_sb_lines_by_filter(
    db_sb: Any,
    spec: FreightInputSpec,
) -> list[dict[str, Any]]:
    excluded_sql = excluded_document_sql_in_list()
    clauses = [f"DocumentosCodigo NOT IN ({excluded_sql})"]
    params: list[Any] = []
    if spec.doc_code:
        clauses.append("DocumentosCodigo = %s")
        params.append(spec.doc_code)
    if spec.vendedor_codigo:
        clauses.append("vendedor_codigo = %s")
        params.append(spec.vendedor_codigo)
    if spec.date_from:
        clauses.append("Fecha >= %s")
        params.append(spec.date_from)
    if spec.date_to:
        clauses.append("Fecha <= %s")
        params.append(spec.date_to)
    if spec.cliente_ident:
        clauses.append("TercerosIdentificacion = %s")
        params.append(spec.cliente_ident)
    if spec.ciudad:
        clauses.append("UPPER(LTRIM(RTRIM(ciudad))) = %s")
        params.append(spec.ciudad.strip().upper())

    sql = f"""
SELECT DocumentosCodigo, NumeroDocumento, CONVERT(varchar(10), Fecha, 23) AS fecha,
       TercerosIdentificacion, TercerosNombres,
       COALESCE(departamento, '') AS departamento,
       COALESCE(ciudad, '') AS ciudad,
       COALESCE(vendedor_codigo, '') AS vendedor_codigo,
       COALESCE(VendedorAsignado, '') AS VendedorAsignado,
       ArticulosID, ArticulosCodigo, ArticulosNombre,
       COALESCE(categoria, '') AS categoria,
       COALESCE(subcategoria, '') AS subcategoria,
       Cantidad, TotalSinIva, ValorCosto
FROM banco_datos
WHERE {" AND ".join(clauses)}
"""
    return list(db_sb.execute_query(sql, tuple(params)))


def _fetch_j3_docs_metadata_and_lines(
    db_j3: Any,
    doc_numbers: Sequence[int],
    *,
    min_date: str,
) -> tuple[
    dict[tuple[str, int], dict[str, Any]], dict[tuple[str, int], list[dict[str, Any]]]
]:
    """Fetch J3 headers/totals + detail lines (multiplying unit prices by Cantidad)."""
    if not doc_numbers:
        return {}, {}
    headers: dict[tuple[str, int], dict[str, Any]] = {}
    lines_map: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)

    for batch in _chunks(list(doc_numbers), 200):
        placeholders = ", ".join(["%s"] * len(batch))
        params: list[Any] = list(batch)
        date_clause = ""
        if min_date:
            date_clause = "AND v.Fecha >= %s"
            params.append(min_date)

        sql_head = f"""
SELECT d.DocumentosCodigo, v.NumeroDocumento,
       CONVERT(varchar(10), v.Fecha, 23) AS fecha,
       t.TercerosIdentificacion, t.TercerosNombres,
       COALESCE(c.CiudadNombre, '') AS ciudad,
       COALESCE(vd.VendedorCodigo, '') AS vendedor_codigo,
       COALESCE(vd.VendedorNombre, '') AS vendedor_nombre,
       (tot.SubTotal - COALESCE(tot.Descuento, 0)) AS j3_net_subtotal,
       COALESCE(tot.ValorFlete, 0) AS j3_valor_flete
FROM InvVentas v
JOIN AdmDocumentos d ON d.DocumentosID = v.DocumentosID
JOIN AdmTerceros t ON t.TercerosID = v.TercerosID
LEFT JOIN AdmCiudad c ON c.CiudadID = t.CiudadID
        LEFT JOIN AdmVendedor vd ON vd.VendedorID = v.VendedorID
        LEFT JOIN InvVentasTotales tot ON tot.VentaID = v.VentaID
        WHERE v.NumeroDocumento IN ({placeholders}) {date_clause}
"""
        for r in db_j3.execute_query(sql_head, tuple(params)):
            key = (
                str(r["DocumentosCodigo"]).strip().upper(),
                int(r["NumeroDocumento"]),
            )
            headers[key] = dict(r)

        sql_det = f"""
SELECT d.DocumentosCodigo, v.NumeroDocumento,
       CONVERT(varchar(10), v.Fecha, 23) AS fecha,
       t.TercerosIdentificacion, t.TercerosNombres,
       COALESCE(c.CiudadNombre, '') AS ciudad,
       COALESCE(vd.VendedorCodigo, '') AS vendedor_codigo,
       COALESCE(vd.VendedorNombre, '') AS vendedor_nombre,
       a.ArticulosID, a.ArticulosCodigo, a.ArticulosNombre,
       COALESCE(a.ArticulosPeso, 0) AS ArticulosPeso,
       det.Cantidad,
       det.VentaSinIva AS unit_venta_sin_iva,
       det.ValorCosto AS unit_valor_costo
FROM InvVentas v
JOIN AdmDocumentos d ON d.DocumentosID = v.DocumentosID
JOIN AdmTerceros t ON t.TercerosID = v.TercerosID
LEFT JOIN AdmCiudad c ON c.CiudadID = t.CiudadID
LEFT JOIN AdmVendedor vd ON vd.VendedorID = v.VendedorID
JOIN InvVentasDetalle det ON det.VentaID = v.VentaID
JOIN AdmArticulos a ON a.ArticulosID = det.ArticulosID
WHERE v.NumeroDocumento IN ({placeholders}) {date_clause}
"""
        for r in db_j3.execute_query(sql_det, tuple(params)):
            key = (
                str(r["DocumentosCodigo"]).strip().upper(),
                int(r["NumeroDocumento"]),
            )
            lines_map[key].append(dict(r))

    return headers, lines_map


def _fetch_article_weights(
    db_j3: Any,
    art_ids: Sequence[int],
) -> dict[int, float]:
    if not art_ids:
        return {}
    weights: dict[int, float] = {}
    for batch in _chunks(sorted(set(art_ids)), 200):
        placeholders = ", ".join(["%s"] * len(batch))
        sql = f"SELECT ArticulosID, COALESCE(ArticulosPeso, 0) AS ArticulosPeso FROM AdmArticulos WHERE ArticulosID IN ({placeholders})"
        for r in db_j3.execute_query(sql, tuple(batch)):
            weights[int(r["ArticulosID"])] = float(r["ArticulosPeso"] or 0.0)
    return weights


def _expand_same_day_sb_docs(
    db_sb: Any,
    existing_rows: Sequence[dict[str, Any]],
    *,
    doc_code: str | None,
) -> list[dict[str, Any]]:
    pairs = sorted(
        {
            (str(r["TercerosIdentificacion"]).strip(), str(r["fecha"])[:10])
            for r in existing_rows
            if r.get("TercerosIdentificacion") and r.get("fecha")
        }
    )
    if not pairs:
        return []
    excluded_sql = excluded_document_sql_in_list()
    extra_rows: list[dict[str, Any]] = []
    # Query per distinct date (fast, clean %s parameterization)
    by_date: dict[str, list[str]] = defaultdict(list)
    for ident, dt in pairs:
        by_date[dt].append(ident)
    for dt, idents in by_date.items():
        for batch in _chunks(idents, 150):
            ph = ", ".join(["%s"] * len(batch))
            doc_filter = "AND DocumentosCodigo = %s" if doc_code else ""
            sql = f"""
SELECT DocumentosCodigo, NumeroDocumento, CONVERT(varchar(10), Fecha, 23) AS fecha,
       TercerosIdentificacion, TercerosNombres,
       COALESCE(departamento, '') AS departamento,
       COALESCE(ciudad, '') AS ciudad,
       COALESCE(vendedor_codigo, '') AS vendedor_codigo,
       COALESCE(VendedorAsignado, '') AS VendedorAsignado,
       ArticulosID, ArticulosCodigo, ArticulosNombre,
       COALESCE(categoria, '') AS categoria,
       COALESCE(subcategoria, '') AS subcategoria,
       Cantidad, TotalSinIva, ValorCosto
FROM banco_datos
WHERE Fecha >= %s AND Fecha < DATEADD(day, 1, CAST(%s AS date))
  AND TercerosIdentificacion IN ({ph})
  AND DocumentosCodigo NOT IN ({excluded_sql}) {doc_filter}
"""
            full_params: list[Any] = [dt, dt] + batch + ([doc_code] if doc_code else [])
            extra_rows.extend(db_sb.execute_query(sql, tuple(full_params)))
    return extra_rows


# ---------------------------------------------------------------------------
# Analysis execution
# ---------------------------------------------------------------------------


def run_freight_analysis(
    spec: FreightInputSpec,
    config: FreightAnalysisConfig | None = None,
    *,
    db_sb: Any | None = None,
    db_j3: Any | None = None,
) -> dict[str, Any]:
    """Run complete freight & profitability analysis and return structured report dict."""
    cfg = config or get_default_config()
    sb = db_sb or get_database()
    j3 = db_j3 or get_database("J3System")

    workbook: ExcelWorkbookSummary | None = None
    target_docs: list[int] = sorted(set(spec.invoice_numbers))
    if spec.xlsx_path:
        workbook = parse_cargue_workbook(spec.xlsx_path, sheet_name=spec.sheet_name)
        target_docs = workbook.unique_doc_numbers

    # Fetch commercial lines from banco_datos
    if target_docs:
        sb_rows = _fetch_sb_lines_by_docs(
            sb,
            target_docs,
            min_date=spec.min_invoice_date,
            doc_code=spec.doc_code,
        )
    else:
        sb_rows = _fetch_sb_lines_by_filter(sb, spec)

    sb_doc_set = {int(r["NumeroDocumento"]) for r in sb_rows}
    extra_sister_docs: list[int] = []
    extra_sister_with_freight: list[int] = []
    if sb_rows:
        expanded = _expand_same_day_sb_docs(sb, sb_rows, doc_code=spec.doc_code)
        expanded_docs = {int(r["NumeroDocumento"]) for r in expanded}
        extra_sister_docs = sorted(expanded_docs - sb_doc_set)
        extra_sister_with_freight = sorted(
            {
                int(r["NumeroDocumento"])
                for r in expanded
                if int(r["NumeroDocumento"]) in set(extra_sister_docs)
                and _is_freight_line(
                    str(r.get("ArticulosCodigo") or ""),
                    str(r.get("ArticulosNombre") or ""),
                    cfg,
                )
            }
        )
        if spec.expand_same_day_baskets and extra_sister_docs:
            sb_rows = expanded
            sb_doc_set = expanded_docs

    all_query_docs = sorted(set(target_docs) | sb_doc_set)
    j3_headers, j3_lines_map = _fetch_j3_docs_metadata_and_lines(
        j3,
        all_query_docs,
        min_date=spec.min_invoice_date if target_docs else (spec.date_from or ""),
    )

    # Identify J3-only commercial docs (lag) vs canonically excluded docs (e.g. TS) vs missing
    excluded_set = set(CANONICAL_EXCLUDED_DOCUMENT_CODES)
    j3_only_commercial_docs: list[int] = []
    excluded_docs: dict[int, dict[str, Any]] = {}
    missing_docs: list[int] = []
    synthetic_j3_lines: list[dict[str, Any]] = []

    for doc in target_docs:
        if doc in sb_doc_set:
            continue
        # Look up matching J3 doc codes for this number
        candidates = [(dc, num) for (dc, num) in j3_headers.keys() if num == doc]
        # Prefer non-excluded doc code if multiple; otherwise inspect excluded (e.g. TS)
        non_excl = [k for k in candidates if k[0] not in excluded_set]
        if non_excl:
            chosen_key = (
                (spec.doc_code, doc)
                if spec.doc_code and (spec.doc_code, doc) in non_excl
                else non_excl[0]
            )
            j3_only_commercial_docs.append(doc)
            hdr = j3_headers[chosen_key]
            for det in j3_lines_map.get(chosen_key, []):
                qty = float(det.get("Cantidad") or 0.0)
                mult = qty if cfg.benchmark.j3_unit_price_rule else 1.0
                synthetic_j3_lines.append(
                    {
                        "DocumentosCodigo": chosen_key[0],
                        "NumeroDocumento": doc,
                        "fecha": det.get("fecha") or hdr.get("fecha"),
                        "TercerosIdentificacion": det.get("TercerosIdentificacion")
                        or hdr.get("TercerosIdentificacion"),
                        "TercerosNombres": det.get("TercerosNombres")
                        or hdr.get("TercerosNombres"),
                        "departamento": "",
                        "ciudad": det.get("ciudad") or hdr.get("ciudad") or "",
                        "vendedor_codigo": det.get("vendedor_codigo")
                        or hdr.get("vendedor_codigo")
                        or "",
                        "VendedorAsignado": det.get("vendedor_nombre") or "",
                        "ArticulosID": det.get("ArticulosID"),
                        "ArticulosCodigo": det.get("ArticulosCodigo") or "",
                        "ArticulosNombre": det.get("ArticulosNombre") or "",
                        "categoria": "",
                        "subcategoria": "",
                        "Cantidad": qty,
                        "TotalSinIva": float(det.get("unit_venta_sin_iva") or 0.0)
                        * mult,
                        "ValorCosto": float(det.get("unit_valor_costo") or 0.0) * mult,
                        "_source": "j3_lag",
                    }
                )
        else:
            excl_cand = [k for k in candidates if k[0] in excluded_set]
            if excl_cand:
                chosen_key = excl_cand[0]
                hdr = j3_headers[chosen_key]
                det_rows = j3_lines_map.get(chosen_key, [])
                kg_fis = sum(
                    float(d.get("Cantidad") or 0.0)
                    * float(d.get("ArticulosPeso") or 0.0)
                    for d in det_rows
                )
                excluded_docs[doc] = {
                    "doc_number": doc,
                    "doc_code": chosen_key[0],
                    "fecha": str(hdr.get("fecha") or ""),
                    "tercero": str(hdr.get("TercerosNombres") or ""),
                    "ciudad": str(hdr.get("ciudad") or ""),
                    "n_items": len(det_rows),
                    "physical_kg": kg_fis,
                }
            else:
                missing_docs.append(doc)

    # Merge commercial lines (banco_datos + J3 lag fallback)
    commercial_lines: list[dict[str, Any]] = []
    for r in sb_rows:
        item = dict(r)
        item["_source"] = "banco_datos"
        commercial_lines.append(item)
    commercial_lines.extend(synthetic_j3_lines)

    # Fetch physical weights from AdmArticulos for all ArticulosID
    art_ids = [
        int(r["ArticulosID"])
        for r in commercial_lines
        if r.get("ArticulosID") is not None
    ]
    weights_map = _fetch_article_weights(j3, art_ids)

    # Reconcile banco_datos vs J3 header SubTotal - Descuento
    sb_by_doc: dict[int, float] = defaultdict(float)
    doc_meta: dict[int, dict[str, Any]] = {}
    for r in commercial_lines:
        dnum = int(r["NumeroDocumento"])
        sb_by_doc[dnum] += float(r.get("TotalSinIva") or 0.0)
        if dnum not in doc_meta:
            doc_meta[dnum] = {
                "doc_number": dnum,
                "doc_code": str(r.get("DocumentosCodigo") or "FED").strip(),
                "fecha": str(r.get("fecha") or "")[:10],
                "cliente_id": str(r.get("TercerosIdentificacion") or "").strip(),
                "cliente": str(r.get("TercerosNombres") or "").strip(),
                "departamento": str(r.get("departamento") or "").strip(),
                "ciudad": str(r.get("ciudad") or "").strip(),
                "vendedor_sb": str(r.get("vendedor_codigo") or "").strip(),
                "source": r["_source"],
            }

    reconciliation_diffs: list[dict[str, Any]] = []
    for dnum, meta in doc_meta.items():
        j3_h = j3_headers.get((meta["doc_code"], dnum))
        if j3_h:
            j3_net = float(j3_h.get("j3_net_subtotal") or 0.0)
            diff = sb_by_doc[dnum] - j3_net
            if abs(diff) > 10.0:
                reconciliation_diffs.append(
                    {
                        "doc_number": dnum,
                        "sb_ventas": sb_by_doc[dnum],
                        "j3_net": j3_net,
                        "diff": diff,
                    }
                )
            meta["vendedor_j3"] = str(j3_h.get("vendedor_codigo") or "").strip()
        else:
            meta["vendedor_j3"] = ""

    # Step 1: Consolidate lines by (cliente_id, fecha, sku_code) for volumetric tank stacking
    basket_sku_groups: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(
        lambda: {"qty": 0.0, "physical_kg": 0.0, "name": "", "line_indices": []}
    )
    enriched_lines: list[dict[str, Any]] = []
    for idx, r in enumerate(commercial_lines):
        dnum = int(r["NumeroDocumento"])
        aid = int(r["ArticulosID"]) if r.get("ArticulosID") is not None else -1
        code = str(r.get("ArticulosCodigo") or "").strip()
        name = str(r.get("ArticulosNombre") or "").strip()
        qty = float(r.get("Cantidad") or 0.0)
        ventas = float(r.get("TotalSinIva") or 0.0)
        costo = float(r.get("ValorCosto") or 0.0)
        is_freight = _is_freight_line(code, name, cfg)
        pu = 0.0 if is_freight else weights_map.get(aid, 0.0)
        phys_kg = qty * pu
        meta = doc_meta[dnum]

        item = {
            "doc_number": dnum,
            "fecha": meta["fecha"],
            "cliente_id": meta["cliente_id"],
            "cliente": meta["cliente"],
            "departamento": meta["departamento"],
            "ciudad": meta["ciudad"],
            "art_id": aid,
            "sku_code": code,
            "sku_name": name,
            "categoria": str(r.get("categoria") or "").strip(),
            "subcategoria": str(r.get("subcategoria") or "").strip(),
            "qty": qty,
            "unit_weight_kg": pu,
            "physical_kg": phys_kg,
            "billable_kg": phys_kg,
            "vol_method": "Servicio transporte"
            if is_freight
            else "Peso real (bascula)",
            "is_freight": is_freight,
            "is_long": False
            if is_freight
            else has_long_item_name(name, cfg.volumetric),
            "ventas": ventas,
            "costo": costo,
            "utilidad": ventas - costo,
            "merch_ventas": 0.0 if is_freight else ventas,
            "merch_costo": 0.0 if is_freight else costo,
            "flete_cobrado": ventas if is_freight else 0.0,
        }
        enriched_lines.append(item)
        if not is_freight:
            bkey = (meta["cliente_id"], meta["fecha"], code)
            grp = basket_sku_groups[bkey]
            grp["qty"] += qty
            grp["physical_kg"] += phys_kg
            grp["name"] = name
            grp["line_indices"].append(idx)

    # Step 2: Compute billable_kg per (basket, sku) and allocate back proportionally
    for bkey, grp in basket_sku_groups.items():
        tot_qty = grp["qty"]
        tot_phys = grp["physical_kg"]
        bill_total, method = compute_sku_basket_billable_kg(
            grp["name"], tot_qty, tot_phys, cfg.volumetric
        )
        for li in grp["line_indices"]:
            row = enriched_lines[li]
            if tot_qty > 0:
                share = row["qty"] / tot_qty
            else:
                share = 1.0 / len(grp["line_indices"])
            row["billable_kg"] = bill_total * share
            row["vol_method"] = method

    # Step 3: Aggregate to unique invoices and customer+day baskets
    is_caqueta_context = False
    if workbook:
        title_join = " ".join(workbook.title_lines).upper()
        is_caqueta_context = "CAQUETA" in title_join or "CAQUETÁ" in title_join
    elif any(
        "CAQUETA" in normalize_place_name(m["departamento"]) for m in doc_meta.values()
    ):
        is_caqueta_context = True

    doc_agg: dict[int, dict[str, Any]] = {}
    basket_agg: dict[tuple[str, str], dict[str, Any]] = {}

    for dnum, meta in doc_meta.items():
        tariff, t_status, t_note = resolve_destination_tariff(
            meta["ciudad"],
            meta["departamento"],
            cfg,
            is_caqueta_cargue_context=is_caqueta_context,
        )
        doc_agg[dnum] = {
            **meta,
            "tariff": tariff,
            "tariff_key": tariff.key,
            "destination_label": meta["ciudad"] or "Sin ciudad",
            "tariff_status": t_status,
            "tariff_note": t_note,
            "ventas": 0.0,
            "costo": 0.0,
            "utilidad_antes": 0.0,
            "merch_ventas": 0.0,
            "merch_costo": 0.0,
            "flete_cobrado": 0.0,
            "physical_kg": 0.0,
            "billable_kg": 0.0,
            "has_long": False,
            "recommended_fee": 0.0,
            "long_surcharge_applied": False,
            "carrier_cost_probable": 0.0,
            "carrier_cost_min": 0.0,
            "carrier_cost_max": 0.0,
        }

    for row in enriched_lines:
        d = doc_agg[row["doc_number"]]
        d["ventas"] += row["ventas"]
        d["costo"] += row["costo"]
        d["utilidad_antes"] += row["utilidad"]
        d["merch_ventas"] += row["merch_ventas"]
        d["merch_costo"] += row["merch_costo"]
        d["flete_cobrado"] += row["flete_cobrado"]
        d["physical_kg"] += row["physical_kg"]
        d["billable_kg"] += row["billable_kg"]
        if row["is_long"]:
            d["has_long"] = True

    # Group invoices into customer+day baskets for delivery minimums & carrier costs
    for dnum, d in doc_agg.items():
        bkey = (d["cliente_id"], d["fecha"])
        if bkey not in basket_agg:
            basket_agg[bkey] = {
                "cliente_id": d["cliente_id"],
                "cliente": d["cliente"],
                "fecha": d["fecha"],
                "ciudad": d["ciudad"],
                "departamento": d["departamento"],
                "tariff": d["tariff"],
                "tariff_status": d["tariff_status"],
                "tariff_note": d["tariff_note"],
                "doc_numbers": [],
                "ventas": 0.0,
                "costo": 0.0,
                "utilidad_antes": 0.0,
                "merch_ventas": 0.0,
                "flete_cobrado": 0.0,
                "physical_kg": 0.0,
                "billable_kg": 0.0,
                "has_long": False,
                "recommended_fee": 0.0,
                "base_recommended_fee": 0.0,
                "long_surcharge_applied": False,
                "carrier_cost_probable": 0.0,
                "carrier_cost_min": 0.0,
                "carrier_cost_max": 0.0,
            }
        b = basket_agg[bkey]
        b["doc_numbers"].append(dnum)
        b["ventas"] += d["ventas"]
        b["costo"] += d["costo"]
        b["utilidad_antes"] += d["utilidad_antes"]
        b["merch_ventas"] += d["merch_ventas"]
        b["flete_cobrado"] += d["flete_cobrado"]
        b["physical_kg"] += d["physical_kg"]
        b["billable_kg"] += d["billable_kg"]
        if d["has_long"]:
            b["has_long"] = True

    # Compute basket freight costs & recommended tariffs, then push back to docs
    for bkey, b in basket_agg.items():
        t: DestinationTariff = b["tariff"]
        tons = b["billable_kg"] / 1000.0
        base_rec = max(tons * t.recommended_cop_per_ton, t.minimum_cop)
        rec = base_rec
        long_applied = False
        if b["has_long"] and cfg.volumetric.long_item_min_fee_cop > rec:
            rec = cfg.volumetric.long_item_min_fee_cop
            long_applied = True
        b["base_recommended_fee"] = base_rec
        b["recommended_fee"] = rec
        b["long_surcharge_applied"] = long_applied
        b["carrier_cost_probable"] = tons * t.carrier_probable_cop_per_ton
        b["carrier_cost_min"] = tons * t.carrier_min_cop_per_ton
        b["carrier_cost_max"] = tons * t.carrier_max_cop_per_ton

        b_docs = [doc_agg[dn] for dn in b["doc_numbers"]]
        tot_bill = sum(x["billable_kg"] for x in b_docs)
        tot_sales = sum(x["ventas"] for x in b_docs)
        for x in b_docs:
            if tot_bill > 0:
                w = x["billable_kg"] / tot_bill
            elif tot_sales > 0:
                w = x["ventas"] / tot_sales
            else:
                w = 1.0 / len(b_docs)
            x["recommended_fee"] = rec * w
            x["long_surcharge_applied"] = long_applied
            x["carrier_cost_probable"] = b["carrier_cost_probable"] * w
            x["carrier_cost_min"] = b["carrier_cost_min"] * w
            x["carrier_cost_max"] = b["carrier_cost_max"] * w

    # Step 4: Allocate across Excel cargues cleanly without double-counting
    cargue_rows: list[dict[str, Any]] = []
    if workbook:
        # Compute effective weight weights per doc across cargue entries
        doc_cargue_entries: dict[int, list[CargueEntry]] = defaultdict(list)
        for cg in workbook.cargues:
            for e in cg.entries:
                if e.doc_number in doc_agg:
                    doc_cargue_entries[e.doc_number].append(e)

        doc_entry_shares: dict[tuple[int, int], float] = {}
        for dnum, entries in doc_cargue_entries.items():
            sum_eff = sum(max(0.0, e.effective_sheet_kg) for e in entries)
            for idx_e, e in enumerate(entries):
                if sum_eff > 0:
                    share = max(0.0, e.effective_sheet_kg) / sum_eff
                else:
                    # Single carry-over / 0-kg entry keeps 100% on its first entry
                    share = 1.0 if idx_e == 0 else 0.0
                doc_entry_shares[(e.cargue_idx, e.row_number)] = share

        for cg in workbook.cargues:
            c_ventas = 0.0
            c_costo = 0.0
            c_util_b = 0.0
            c_flete = 0.0
            c_phys = 0.0
            c_bill = 0.0
            c_rec = 0.0
            c_prob = 0.0
            c_min = 0.0
            c_max = 0.0
            c_ts_kg = 0.0
            c_ts_docs = 0
            c_sheet_kg = 0.0
            c_comm_unique = 0.0
            c_pend_notes: list[str] = []
            dest_counts: dict[str, float] = defaultdict(float)

            for e in cg.entries:
                c_sheet_kg += e.effective_sheet_kg
                if e.doc_number in excluded_docs:
                    ex = excluded_docs[e.doc_number]
                    c_ts_kg += ex["physical_kg"]
                    c_ts_docs += 1
                    continue
                if e.doc_number not in doc_agg:
                    continue
                d = doc_agg[e.doc_number]
                share = doc_entry_shares.get((e.cargue_idx, e.row_number), 0.0)
                if e.raw_sheet_kg is None and share == 0.0:
                    c_pend_notes.append(
                        f"{e.doc_number} ({e.note or e.flag or 'pendiente'})"
                    )
                c_comm_unique += share
                c_ventas += d["ventas"] * share
                c_costo += d["costo"] * share
                c_util_b += d["utilidad_antes"] * share
                c_flete += d["flete_cobrado"] * share
                c_phys += d["physical_kg"] * share
                c_bill += d["billable_kg"] * share
                c_rec += d["recommended_fee"] * share
                c_prob += d["carrier_cost_probable"] * share
                c_min += d["carrier_cost_min"] * share
                c_max += d["carrier_cost_max"] * share
                dest_counts[d["destination_label"]] += d["ventas"] * share

            top_dest = (
                max(dest_counts.items(), key=lambda kv: kv[1])[0]
                if dest_counts
                else "-"
            )
            bench4 = c_ventas * cfg.benchmark.sales_benchmark_pct
            cargue_rows.append(
                {
                    "idx": cg.idx,
                    "label": cg.label,
                    "fecha": cg.dispatch_date,
                    "vehiculo": cg.vehicle,
                    "total_rows": len(cg.entries),
                    "comm_docs_alloc": c_comm_unique,
                    "ts_docs": c_ts_docs,
                    "ts_kg": c_ts_kg,
                    "sheet_kg": c_sheet_kg,
                    "top_destination": top_dest,
                    "ventas": c_ventas,
                    "costo": c_costo,
                    "utilidad_antes": c_util_b,
                    "rent_antes_pct": safe_div(c_util_b, c_ventas) * 100.0,
                    "flete_cobrado": c_flete,
                    "physical_kg": c_phys,
                    "billable_kg": c_bill,
                    "recommended_fee": c_rec,
                    "gap_recommended": c_flete - c_rec,
                    "carrier_cost_probable": c_prob,
                    "carrier_cost_min": c_min,
                    "carrier_cost_max": c_max,
                    "coverage_real_pct": safe_div(c_flete, c_prob) * 100.0,
                    "gap_real": c_flete - c_prob,
                    "benchmark_4pct": bench4,
                    "utilidad_despues_4pct": c_util_b - bench4,
                    "rent_despues_4pct": safe_div(c_util_b - bench4, c_ventas) * 100.0,
                    "utilidad_despues_real": c_util_b - c_prob,
                    "rent_despues_real_pct": safe_div(c_util_b - c_prob, c_ventas)
                    * 100.0,
                    "pendientes_note": "; ".join(c_pend_notes),
                }
            )

    # Step 5: Portfolio Totals (strictly deduplicated over commercial docs)
    tot_ventas = sum(d["ventas"] for d in doc_agg.values())
    tot_costo = sum(d["costo"] for d in doc_agg.values())
    tot_util_b = sum(d["utilidad_antes"] for d in doc_agg.values())
    tot_merch_v = sum(d["merch_ventas"] for d in doc_agg.values())
    tot_merch_c = sum(d["merch_costo"] for d in doc_agg.values())
    tot_flete = sum(d["flete_cobrado"] for d in doc_agg.values())
    tot_phys = sum(d["physical_kg"] for d in doc_agg.values())
    tot_bill = sum(d["billable_kg"] for d in doc_agg.values())
    tot_rec = sum(d["recommended_fee"] for d in doc_agg.values())
    tot_prob = sum(d["carrier_cost_probable"] for d in doc_agg.values())
    tot_min = sum(d["carrier_cost_min"] for d in doc_agg.values())
    tot_max = sum(d["carrier_cost_max"] for d in doc_agg.values())
    tot_bench4 = tot_ventas * cfg.benchmark.sales_benchmark_pct
    tot_ts_kg = sum(ex["physical_kg"] for ex in excluded_docs.values())

    summary = {
        "commercial_docs": len(doc_agg),
        "baskets_count": len(basket_agg),
        "customers_count": len({d["cliente_id"] for d in doc_agg.values()}),
        "excluded_docs_count": len(excluded_docs),
        "excluded_physical_kg": tot_ts_kg,
        "j3_only_lag_docs_count": len(j3_only_commercial_docs),
        "missing_docs_count": len(missing_docs),
        "extra_sister_docs_found": extra_sister_docs,
        "extra_sister_with_freight": extra_sister_with_freight,
        "ventas_netas": tot_ventas,
        "costo_mercancia": tot_costo,
        "ganancia_pura_mercancia": tot_merch_v - tot_merch_c,
        "flete_cobrado": tot_flete,
        "flete_cobrado_pct": safe_div(tot_flete, tot_ventas) * 100.0,
        "utilidad_antes": tot_util_b,
        "rent_antes_pct": safe_div(tot_util_b, tot_ventas) * 100.0,
        "benchmark_4pct": tot_bench4,
        "utilidad_despues_4pct": tot_util_b - tot_bench4,
        "rent_despues_4pct": safe_div(tot_util_b - tot_bench4, tot_ventas) * 100.0,
        "gap_vs_4pct": tot_flete - tot_bench4,
        "coverage_4pct": safe_div(tot_flete, tot_bench4) * 100.0,
        "physical_kg": tot_phys,
        "billable_kg": tot_bill,
        "volumetric_uplift_kg": tot_bill - tot_phys,
        "carrier_cost_probable": tot_prob,
        "carrier_cost_min": tot_min,
        "carrier_cost_max": tot_max,
        "carrier_cost_pct_sales": safe_div(tot_prob, tot_ventas) * 100.0,
        "coverage_real_pct": safe_div(tot_flete, tot_prob) * 100.0,
        "gap_vs_real": tot_flete - tot_prob,
        "utilidad_despues_real": tot_util_b - tot_prob,
        "rent_despues_real_pct": safe_div(tot_util_b - tot_prob, tot_ventas) * 100.0,
        "recommended_tariff_total": tot_rec,
        "recommended_pct_sales": safe_div(tot_rec, tot_ventas) * 100.0,
        "recommended_coverage_real_pct": safe_div(tot_rec, tot_prob) * 100.0,
        "gap_billed_vs_recommended": tot_flete - tot_rec,
        "additional_revenue_with_recommended": tot_rec - tot_flete,
    }

    # Step 6: Per-destination breakdown
    dest_map: dict[str, dict[str, Any]] = {}
    for d in doc_agg.values():
        key = d["destination_label"]
        if key not in dest_map:
            t: DestinationTariff = d["tariff"]
            dest_map[key] = {
                "destination": key,
                "departamento": d["departamento"],
                "tariff_label": t.label,
                "tariff_rate_per_ton": t.recommended_cop_per_ton,
                "tariff_min_cop": t.minimum_cop,
                "carrier_rate_per_ton": t.carrier_probable_cop_per_ton,
                "is_in_official_table": t.is_in_official_table,
                "tariff_status": d["tariff_status"],
                "tariff_note": d["tariff_note"],
                "docs": 0,
                "clients": set(),
                "ventas": 0.0,
                "utilidad_antes": 0.0,
                "flete_cobrado": 0.0,
                "physical_kg": 0.0,
                "billable_kg": 0.0,
                "recommended_fee": 0.0,
                "carrier_cost_probable": 0.0,
            }
        m = dest_map[key]
        m["docs"] += 1
        m["clients"].add(d["cliente_id"])
        m["ventas"] += d["ventas"]
        m["utilidad_antes"] += d["utilidad_antes"]
        m["flete_cobrado"] += d["flete_cobrado"]
        m["physical_kg"] += d["physical_kg"]
        m["billable_kg"] += d["billable_kg"]
        m["recommended_fee"] += d["recommended_fee"]
        m["carrier_cost_probable"] += d["carrier_cost_probable"]

    by_destination: list[dict[str, Any]] = []
    for m in sorted(dest_map.values(), key=lambda x: -x["ventas"]):
        tons_f = m["physical_kg"] / 1000.0
        tons_b = m["billable_kg"] / 1000.0
        by_destination.append(
            {
                "destination": m["destination"],
                "departamento": m["departamento"],
                "tariff_label": m["tariff_label"],
                "tariff_rate_per_ton": m["tariff_rate_per_ton"],
                "tariff_min_cop": m["tariff_min_cop"],
                "is_in_official_table": m["is_in_official_table"],
                "tariff_status": m["tariff_status"],
                "tariff_note": m["tariff_note"],
                "docs": m["docs"],
                "clients": len(m["clients"]),
                "ventas": m["ventas"],
                "utilidad_antes": m["utilidad_antes"],
                "rent_antes_pct": safe_div(m["utilidad_antes"], m["ventas"]) * 100.0,
                "flete_cobrado": m["flete_cobrado"],
                "physical_kg": m["physical_kg"],
                "billable_kg": m["billable_kg"],
                "billed_per_physical_ton": safe_div(m["flete_cobrado"], tons_f),
                "billed_per_billable_ton": safe_div(m["flete_cobrado"], tons_b),
                "recommended_fee": m["recommended_fee"],
                "gap_recommended": m["flete_cobrado"] - m["recommended_fee"],
                "carrier_cost_probable": m["carrier_cost_probable"],
                "coverage_real_pct": safe_div(
                    m["flete_cobrado"], m["carrier_cost_probable"]
                )
                * 100.0,
                "rent_despues_real_pct": safe_div(
                    m["utilidad_antes"] - m["carrier_cost_probable"], m["ventas"]
                )
                * 100.0,
            }
        )

    # Step 7: Per-customer AND per-(customer+day) basket summaries
    cust_map: dict[str, dict[str, Any]] = {}
    for d in doc_agg.values():
        cid = d["cliente_id"] or d["cliente"]
        if cid not in cust_map:
            cust_map[cid] = {
                "cliente_id": cid,
                "cliente": d["cliente"],
                "destination": d["destination_label"],
                "tariff_status": d["tariff_status"],
                "is_in_official_table": d["tariff"].is_in_official_table,
                "docs": 0,
                "baskets": set(),
                "ventas": 0.0,
                "utilidad_antes": 0.0,
                "flete_cobrado": 0.0,
                "physical_kg": 0.0,
                "billable_kg": 0.0,
                "recommended_fee": 0.0,
                "carrier_cost_probable": 0.0,
            }
        c = cust_map[cid]
        c["docs"] += 1
        c["baskets"].add(d["fecha"])
        c["ventas"] += d["ventas"]
        c["utilidad_antes"] += d["utilidad_antes"]
        c["flete_cobrado"] += d["flete_cobrado"]
        c["physical_kg"] += d["physical_kg"]
        c["billable_kg"] += d["billable_kg"]
        c["recommended_fee"] += d["recommended_fee"]
        c["carrier_cost_probable"] += d["carrier_cost_probable"]

    by_customer: list[dict[str, Any]] = []
    for c in sorted(cust_map.values(), key=lambda x: -x["billable_kg"]):
        tons_b = c["billable_kg"] / 1000.0
        bench4 = c["ventas"] * cfg.benchmark.sales_benchmark_pct
        by_customer.append(
            {
                "cliente_id": c["cliente_id"],
                "cliente": c["cliente"],
                "destination": c["destination"],
                "tariff_status": c["tariff_status"],
                "is_in_official_table": c["is_in_official_table"],
                "docs": c["docs"],
                "baskets": len(c["baskets"]),
                "ventas": c["ventas"],
                "utilidad_antes": c["utilidad_antes"],
                "rent_antes_pct": safe_div(c["utilidad_antes"], c["ventas"]) * 100.0,
                "flete_cobrado": c["flete_cobrado"],
                "physical_kg": c["physical_kg"],
                "billable_kg": c["billable_kg"],
                "ventas_per_billable_ton": safe_div(c["ventas"], tons_b),
                "billed_per_billable_ton": safe_div(c["flete_cobrado"], tons_b),
                "recommended_fee": c["recommended_fee"],
                "gap_recommended": c["flete_cobrado"] - c["recommended_fee"],
                "carrier_cost_probable": c["carrier_cost_probable"],
                "rent_despues_4pct": safe_div(c["utilidad_antes"] - bench4, c["ventas"])
                * 100.0,
                "rent_despues_real_pct": safe_div(
                    c["utilidad_antes"] - c["carrier_cost_probable"], c["ventas"]
                )
                * 100.0,
            }
        )

    by_basket: list[dict[str, Any]] = []
    for b in sorted(basket_agg.values(), key=lambda x: -x["billable_kg"]):
        tons_b = b["billable_kg"] / 1000.0
        bench4 = b["ventas"] * cfg.benchmark.sales_benchmark_pct
        by_basket.append(
            {
                "cliente_id": b["cliente_id"],
                "cliente": b["cliente"],
                "fecha": b["fecha"],
                "destination": b["ciudad"] or "Sin ciudad",
                "tariff_label": b["tariff"].label,
                "tariff_status": b["tariff_status"],
                "docs": len(b["doc_numbers"]),
                "doc_numbers": sorted(b["doc_numbers"]),
                "ventas": b["ventas"],
                "utilidad_antes": b["utilidad_antes"],
                "rent_antes_pct": safe_div(b["utilidad_antes"], b["ventas"]) * 100.0,
                "flete_cobrado": b["flete_cobrado"],
                "physical_kg": b["physical_kg"],
                "billable_kg": b["billable_kg"],
                "billed_per_billable_ton": safe_div(b["flete_cobrado"], tons_b),
                "recommended_fee": b["recommended_fee"],
                "long_surcharge_applied": b["long_surcharge_applied"],
                "gap_recommended": b["flete_cobrado"] - b["recommended_fee"],
                "carrier_cost_probable": b["carrier_cost_probable"],
                "benchmark_4pct": bench4,
                "rent_despues_4pct": safe_div(b["utilidad_antes"] - bench4, b["ventas"])
                * 100.0,
                "rent_despues_real_pct": safe_div(
                    b["utilidad_antes"] - b["carrier_cost_probable"], b["ventas"]
                )
                * 100.0,
            }
        )

    # Step 8: Per-product (SKU) analysis, bands, heavy-low-margin & light-high-margin
    sku_map: dict[str, dict[str, Any]] = {}
    for row in enriched_lines:
        if row["is_freight"]:
            continue
        code = row["sku_code"]
        if code not in sku_map:
            sku_map[code] = {
                "sku_code": code,
                "sku_name": row["sku_name"],
                "subcategoria": row["subcategoria"],
                "unit_weight_kg": row["unit_weight_kg"],
                "qty": 0.0,
                "physical_kg": 0.0,
                "billable_kg": 0.0,
                "vol_methods": set(),
                "ventas": 0.0,
                "costo": 0.0,
                "utilidad": 0.0,
                "weighted_carrier_rate_sum": 0.0,
            }
        s = sku_map[code]
        d = doc_agg[row["doc_number"]]
        t_rate = d["tariff"].carrier_probable_cop_per_ton / 1000.0
        s["qty"] += row["qty"]
        s["physical_kg"] += row["physical_kg"]
        s["billable_kg"] += row["billable_kg"]
        s["vol_methods"].add(row["vol_method"])
        s["ventas"] += row["ventas"]
        s["costo"] += row["costo"]
        s["utilidad"] += row["utilidad"]
        s["weighted_carrier_rate_sum"] += row["billable_kg"] * t_rate

    sku_rows: list[dict[str, Any]] = []
    zero_weight_skus: list[dict[str, Any]] = []
    suspected_weight_anomalies: list[dict[str, Any]] = []
    volumetric_skus: list[dict[str, Any]] = []

    florencia_rate_kg = 115.0  # COP/kg floor
    for t in cfg.tariffs:
        if t.key == "FLORENCIA":
            florencia_rate_kg = t.carrier_probable_cop_per_ton / 1000.0
            break

    for s in sku_map.values():
        v = s["ventas"]
        u = s["utilidad"]
        pkg = s["physical_kg"]
        bkg = s["billable_kg"]
        f_florencia = bkg * florencia_rate_kg
        f_dest = s["weighted_carrier_rate_sum"]
        rent_b = safe_div(u, v) * 100.0
        rent_fl = safe_div(u - f_florencia, v) * 100.0
        rent_dest = safe_div(u - f_dest, v) * 100.0
        entry = {
            "sku_code": s["sku_code"],
            "sku_name": s["sku_name"],
            "subcategoria": s["subcategoria"],
            "unit_weight_kg": s["unit_weight_kg"],
            "qty": s["qty"],
            "physical_kg": pkg,
            "billable_kg": bkg,
            "vol_uplift_kg": bkg - pkg,
            "vol_methods": ", ".join(sorted(s["vol_methods"])),
            "ventas": v,
            "utilidad": u,
            "util_per_billable_kg": safe_div(u, bkg) if bkg > 0 else 0.0,
            "value_per_physical_kg": safe_div(v, pkg) if pkg > 0 else 0.0,
            "rent_antes_pct": rent_b,
            "freight_florencia": f_florencia,
            "rent_despues_florencia_pct": rent_fl,
            "freight_dest": f_dest,
            "rent_despues_dest_pct": rent_dest,
        }
        sku_rows.append(entry)
        name_has_declared_kg = bool(
            re.search(r"\b\d+(?:[.,]\d+)?\s*(?:KG|KL|KLS)\b", s["sku_name"], re.I)
            or any(
                kw in s["sku_name"].upper()
                for kw in ("GRANITO", "MARMOLINA", "LADRILLO", "CEMENTO")
            )
        )
        if s["unit_weight_kg"] <= 0.0:
            zero_weight_skus.append(entry)
        elif (
            not name_has_declared_kg
            and pkg >= cfg.benchmark.anomaly_min_physical_kg
            and entry["value_per_physical_kg"]
            < cfg.benchmark.low_value_per_kg_threshold_cop
        ):
            suspected_weight_anomalies.append(entry)
        if bkg - pkg > 0.5:
            volumetric_skus.append(entry)

    # Weight bands (matching vendor 095 structure)
    bands_def = [
        ("Menos de 10 kg", 0.0001, 10.0),
        ("Entre 10 y 50 kg", 10.0, 50.0),
        ("Entre 50 y 200 kg", 50.0, 200.0),
        ("Mas de 200 kg", 200.0, float("inf")),
    ]
    weight_bands: list[dict[str, Any]] = []
    for label, lo, hi in bands_def:
        grp_skus = [x for x in sku_rows if lo <= x["billable_kg"] < hi]
        bv = sum(x["ventas"] for x in grp_skus)
        bu = sum(x["utilidad"] for x in grp_skus)
        bb = sum(x["billable_kg"] for x in grp_skus)
        bf = bb * florencia_rate_kg
        weight_bands.append(
            {
                "band": label,
                "sku_count": len(grp_skus),
                "billable_kg": bb,
                "ventas": bv,
                "utilidad_antes": bu,
                "util_per_kg": safe_div(bu, bb),
                "freight_florencia_pct": safe_div(bf, bv) * 100.0,
                "rent_antes_pct": safe_div(bu, bv) * 100.0,
                "rent_despues_florencia_pct": safe_div(bu - bf, bv) * 100.0,
            }
        )

    # Heavy / low-margin products (where freight destroys or severely erodes margin)
    heavy_low_margin = sorted(
        [
            x
            for x in sku_rows
            if x["billable_kg"] >= 200.0
            and (x["rent_despues_dest_pct"] < 5.0 or x["util_per_billable_kg"] < 260.0)
        ],
        key=lambda x: x["rent_despues_dest_pct"],
    )[:20]

    light_high_margin = sorted(
        [
            x
            for x in sku_rows
            if x["billable_kg"] > 0
            and x["ventas"] >= 300000.0
            and x["util_per_billable_kg"] >= 2000.0
        ],
        key=lambda x: -x["util_per_billable_kg"],
    )[:15]

    # Weight vs profitability correlations
    cust_corr = pearson_corr(
        [c["billable_kg"] for c in by_customer],
        [c["rent_despues_real_pct"] for c in by_customer],
    )
    weighed_skus = [
        x for x in sku_rows if x["billable_kg"] > 0 and x["ventas"] >= 100000
    ]
    sku_corr = pearson_corr(
        [math.log10(max(x["billable_kg"], 1.0)) for x in weighed_skus],
        [x["rent_despues_dest_pct"] for x in weighed_skus],
    )

    # Recommendations tailored dynamically to findings
    recommendations = _build_recommendations(
        summary=summary,
        by_destination=by_destination,
        by_customer=by_customer,
        volumetric_skus=volumetric_skus,
        heavy_low_margin=heavy_low_margin,
        suspected_weight_anomalies=suspected_weight_anomalies,
        zero_weight_skus=zero_weight_skus,
        excluded_docs=excluded_docs,
        cfg=cfg,
    )

    return {
        "meta": {
            "title": spec.title,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "input_mode": "xlsx"
            if workbook
            else ("invoices" if target_docs else "filter"),
            "xlsx_path": spec.xlsx_path,
            "vendedor_filter": spec.vendedor_codigo,
            "date_from": spec.date_from,
            "date_to": spec.date_to,
            "excluded_codes": list(CANONICAL_EXCLUDED_DOCUMENT_CODES),
            "j3_unit_price_rule": cfg.benchmark.j3_unit_price_rule,
        },
        "config": cfg.to_dict(),
        "workbook": asdict(workbook) if workbook else None,
        "coverage": {
            "input_unique_docs": len(target_docs) if target_docs else len(doc_agg),
            "commercial_matched_banco_datos": len(sb_doc_set),
            "commercial_matched_j3_only_lag": j3_only_commercial_docs,
            "excluded_transfer_docs": sorted(
                excluded_docs.values(), key=lambda x: x["doc_number"]
            ),
            "missing_docs": missing_docs,
            "extra_sister_docs_found": extra_sister_docs,
            "extra_sister_with_freight": extra_sister_with_freight,
            "expand_same_day_baskets": spec.expand_same_day_baskets,
            "reconciliation_diffs": reconciliation_diffs,
            "skus_total": len(sku_rows),
            "skus_with_weight": len(sku_rows) - len(zero_weight_skus),
            "zero_weight_skus_sales": sum(x["ventas"] for x in zero_weight_skus),
            "vendor_sb_counts": _count_field(doc_agg.values(), "vendedor_sb"),
            "vendor_j3_counts": _count_field(doc_agg.values(), "vendedor_j3"),
        },
        "summary": summary,
        "by_cargue": cargue_rows,
        "by_destination": by_destination,
        "by_customer": by_customer,
        "by_basket": by_basket,
        "weight_bands": weight_bands,
        "volumetric_skus": sorted(volumetric_skus, key=lambda x: -x["vol_uplift_kg"]),
        "heavy_low_margin": heavy_low_margin,
        "light_high_margin": light_high_margin,
        "zero_weight_skus": sorted(zero_weight_skus, key=lambda x: -x["ventas"]),
        "suspected_weight_anomalies": sorted(
            suspected_weight_anomalies, key=lambda x: x["value_per_physical_kg"]
        ),
        "correlations": {
            "customer_weight_vs_net_rent": cust_corr,
            "sku_log_weight_vs_net_rent": sku_corr,
        },
        "invoices": [
            {
                **{k: v for k, v in inv.items() if k != "tariff"},
                "tariff": asdict(inv["tariff"]),
            }
            for inv in sorted(
                doc_agg.values(), key=lambda x: (x["fecha"], x["doc_number"])
            )
        ],
        "recommendations": recommendations,
    }


def _count_field(rows: Iterable[dict[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        val = str(r.get(key) or "").strip() or "SIN_DATO"
        counts[val] += 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def _build_recommendations(
    *,
    summary: dict[str, Any],
    by_destination: list[dict[str, Any]],
    by_customer: list[dict[str, Any]],
    volumetric_skus: list[dict[str, Any]],
    heavy_low_margin: list[dict[str, Any]],
    suspected_weight_anomalies: list[dict[str, Any]],
    zero_weight_skus: list[dict[str, Any]],
    excluded_docs: dict[int, dict[str, Any]],
    cfg: FreightAnalysisConfig,
) -> list[str]:
    recs: list[str] = []
    add_rev = summary["additional_revenue_with_recommended"]
    cov = summary["coverage_real_pct"]
    recs.append(
        f"**Aplicar la tabla de tarifas por tonelada facturable y su minimo por entrega:** "
        f"hoy el cobro al cliente solo cubre el **{fmt_pct(cov)}** del costo probable del viaje "
        f"({fmt_cop(summary['flete_cobrado'])} vs {fmt_cop(summary['carrier_cost_probable'])}). "
        f"Adoptar las tarifas recomendadas habria generado **{fmt_cop(summary['recommended_tariff_total'])}** "
        f"(**+{fmt_cop(add_rev)}** adicionales), cubriendo el **{fmt_pct(summary['recommended_coverage_real_pct'])}** del costo estimado."
    )

    unmapped = [d for d in by_destination if not d["is_in_official_table"]]
    if unmapped:
        names = ", ".join(f"{d['destination']} ({d['docs']})" for d in unmapped[:6])
        recs.append(
            f"**Definir tarifa oficial para destinos fuera de la tabla base:** "
            f"en este lote aparecieron municipios sin tarifa aprobada — **{names}**. "
            f"Hoy se costearon al piso conservador de Florencia ($115.000/t), pero municipios como "
            f"Cartagena del Chaira o Curillo implican tramos adicionales y probablemente requieren tarifa "
            f"propia ($135.000–$165.000/t) y validar direccion real de entrega para clientes con ciudad fiscal fuera del corredor."
        )

    if volumetric_skus:
        top_v = volumetric_skus[0]
        recs.append(
            f"**Cobrar por volumen en tanques, tuberias de gran diametro, sanitarios y carretillas:** "
            f"la carga pasa de **{fmt_num(summary['physical_kg'] / 1000.0)} t** en bascula a "
            f"**{fmt_num(summary['billable_kg'] / 1000.0)} t facturables** (+{fmt_num(summary['volumetric_uplift_kg'] / 1000.0)} t de espacio). "
            f"El mayor salto estuvo en **{top_v['sku_name']}** ({fmt_num(top_v['physical_kg'], 0)} kg reales vs "
            f"{fmt_num(top_v['billable_kg'], 0)} kg facturables). Exigir apilado sin tapa (hasta 10 tanques) en bodega "
            f"y usar la regla rapida `Litros × 0,92 kg` suelto en cotizaciones."
        )

    zero_freight_custs = [
        c for c in by_customer if c["flete_cobrado"] <= 0 and c["billable_kg"] >= 200
    ]
    if zero_freight_custs:
        names = ", ".join(c["cliente"][:25] for c in zero_freight_custs[:4])
        recs.append(
            f"**Cerrar entregas con $0 de flete o subcobro extremo:** "
            f"{len(zero_freight_custs)} clientes despacharon >=200 kg con **$0 de transporte cobrado** "
            f"(ej. {names}), y varios pedidos grandes de tanques pagaron muy por debajo del tarifario. "
            f"Exigir flete explicito o margen minimo del **{fmt_pct(cfg.min_margin_alert_pct, decimals=0)}** antes de aprobar descuento."
        )

    if heavy_low_margin:
        worst = heavy_low_margin[0]
        recs.append(
            f"**Vigilar productos pesados o voluminosos con margen estrecho:** "
            f"**{worst['sku_code']} {worst['sku_name']}** queda con rentabilidad neta de "
            f"**{fmt_pct(worst['rent_despues_dest_pct'])}** tras descontar el transporte. "
            f"Cemento, pisos/porcelanato economicos, cal, tejas/placas y tanques grandes no pueden despacharse sin flete al cliente."
        )

    if excluded_docs:
        tot_ts = sum(x["physical_kg"] for x in excluded_docs.values())
        recs.append(
            f"**Controlar cupo de traslados internos (`TS` Sika Center):** "
            f"los **{len(excluded_docs)} traslados internos** ocuparon **{fmt_num(tot_ts / 1000.0)} t** "
            f"en los camiones comerciales sin generar venta en factura. Deben contabilizarse en el cupo real del vehiculo "
            f"y asignarse internamente al centro de costo de la sede receptora."
        )

    if suspected_weight_anomalies or zero_weight_skus:
        anom_txt = ", ".join(
            f"{a['sku_code']} ({fmt_num(a['unit_weight_kg'], 2)} kg/u)"
            for a in suspected_weight_anomalies[:3]
        )
        recs.append(
            f"**Depurar pesos maestros en `AdmArticulos` (Sistemas):** "
            f"se detectaron **{len(zero_weight_skus)} productos sin peso (0 kg)** y posibles pesos anomalos "
            f"({anom_txt or 'revisar bajas $/kg'}) que distorsionan las planillas de cargue por bascula."
        )

    return recs


# ---------------------------------------------------------------------------
# Markdown Renderer (Plain Colombian Spanish)
# ---------------------------------------------------------------------------


def render_markdown(report: dict[str, Any]) -> str:
    """Render freight & profitability report as plain-language Colombian Spanish Markdown."""
    s = report["summary"]
    cov = report["coverage"]
    meta = report["meta"]
    wb = report.get("workbook")
    cfg = report["config"]
    vol_cfg = cfg["volumetric"]

    lines: list[str] = [
        f"# {meta['title']}",
        "",
        f"**Fecha de generacion:** {meta['generated_at']}  ",
        (
            f"**Fuente:** `{Path(meta['xlsx_path']).name}` + `banco_datos` + `J3System` "
            if meta.get("xlsx_path")
            else "**Fuente:** `banco_datos` + `J3System` "
        )
        + f"(exclusiones canonicas: `{', '.join(meta['excluded_codes'])}`).  ",
        "**Convenciones:** utilidad = venta neta sin IVA - costo de mercancia; "
        "rentabilidad = utilidad / venta neta; cifras en pesos colombianos (COP, miles con `.`, decimales con `,`).",
        "",
        "---",
        "",
        "## 1. Resumen ejecutivo (lo esencial)",
        "",
        f"- **Cobertura y alcance:** se analizaron **{s['commercial_docs']} facturas comerciales** "
        f"({s['baskets_count']} entregas cliente+dia; {s['customers_count']} clientes)"
        + (
            f" distribuidas en **{len(report['by_cargue'])} cargues** del archivo Excel."
            if report["by_cargue"]
            else "."
        )
        + (
            f" Ademas se identificaron **{s['excluded_docs_count']} traslados internos (`TS` Sika Center)** "
            f"excluidos de ventas ($0), pero que si ocuparon **{fmt_num(s['excluded_physical_kg'] / 1000.0)} t** en camion."
            if s["excluded_docs_count"]
            else ""
        ),
        f"- **Ventas y margen antes de transporte:** ventas netas totales de **{fmt_cop(s['ventas_netas'])}**; "
        f"utilidad antes de flete de **{fmt_cop(s['utilidad_antes'])}** (**{fmt_pct(s['rent_antes_pct'])}**), "
        f"que incluye {fmt_cop(s['ganancia_pura_mercancia'])} de ganancia pura en materiales mas **{fmt_cop(s['flete_cobrado'])}** de flete cobrado al cliente.",
        f"- **Cobrado vs costo real estimado del transporte:** facturamos **{fmt_cop(s['flete_cobrado'])}** "
        f"({fmt_pct(s['flete_cobrado_pct'], 2)} de las ventas), pero mover esa carga cuesta aproximadamente "
        f"**{fmt_cop(s['carrier_cost_probable'])}** (rango entre {fmt_cop(s['carrier_cost_min'])} y {fmt_cop(s['carrier_cost_max'])}). "
        f"La referencia rapida del 4% sobre ventas equivale a **{fmt_cop(s['benchmark_4pct'])}**.",
        f"- **Brecha actual:** el flete cobrado solo cubre el **{fmt_pct(s['coverage_real_pct'])}** del costo probable "
        f"(faltante de **{fmt_cop(s['gap_vs_real'])}** frente al costo por peso y espacio, o **{fmt_cop(s['gap_vs_4pct'])}** frente al 4%).",
        f"- **Utilidad real despues de transporte:** baja de **{fmt_pct(s['rent_antes_pct'])}** antes de flete a "
        f"**{fmt_pct(s['rent_despues_real_pct'])}** ({fmt_cop(s['utilidad_despues_real'])}) con costo probable por peso, "
        f"o **{fmt_pct(s['rent_despues_4pct'])}** ({fmt_cop(s['utilidad_despues_4pct'])}) con la regla del 4%.",
        f"- **Impacto del espacio (peso facturable):** el peso fisico en bascula es **{fmt_num(s['physical_kg'] / 1000.0)} t**, "
        f"pero al cubicar tanques (`Litros × 0,92 kg` suelto; `+21%` en arrume hasta 10), sanitarios, carretillas y tuberia de gran diametro, "
        f"el peso facturable sube a **{fmt_num(s['billable_kg'] / 1000.0)} t** (+{fmt_num(s['volumetric_uplift_kg'] / 1000.0)} t por volumen).",
        f"- **Con la tabla de tarifas recomendada:** se habria recaudado **{fmt_cop(s['recommended_tariff_total'])}** "
        f"(**+{fmt_cop(s['additional_revenue_with_recommended'])}** frente a lo cobrado hoy), cubriendo el "
        f"**{fmt_pct(s['recommended_coverage_real_pct'])}** del costo probable del flete.",
        "",
        "---",
        "",
        "## 2. Glosario rapido (para gerencia, compras y ventas)",
        "",
        "| Termino | Que significa en palabras sencillas |",
        "|---|---|",
        "| **Peso real (bascula)** | Lo que pesa la mercancia en balanza segun la ficha `AdmArticulos.ArticulosPeso`. |",
        f"| **Peso por volumen (espacio)** | Kilos equivalentes al espacio ocupado en camion: en Colombia las transportadoras cobran **{fmt_num(vol_cfg['density_kg_per_m3'], 0)} kg/m³**. |",
        "| **Peso facturable** | Siempre es el **mayor entre peso real y peso por volumen**. Cemento o acero pagan por bascula; tanques, sanitarios, carretillas y tubos grandes pagan por espacio. |",
        "| **Regla rapida por litros** | Para tanques y bebederos: `Litros × 0,92 kg` para el primer tanque (`Litros ÷ 1.000 × 2,3 espacio × 400 kg/m³`) y **`+21%` por cada unidad adicional apilada sin tapa** (max. 10 por pila). |",
        "| **Canasta (cliente + dia)** | Todas las facturas del mismo cliente en el mismo dia. Sirve para no perder fletes facturados aparte ni aplicar mal minimos de entrega. |",
        "| **Utilidad antes vs despues de flete** | **Antes:** ganancia contable incluyendo el flete facturado al cliente. **Despues:** ganancia neta restante tras descontar el costo total estimado del transporte (regla 4% o costo por peso/destino). |",
        "| **Tarifa conservadora (sin tabla)** | Para destinos que no estaban en la tabla inicial, **no se inventan tarifas**: se aplica el piso minimo del corredor Caqueta (Florencia `$115.000/t`, min. `$45.000`) y se marca con bandera para validacion. |",
        "",
        "---",
        "",
        "## 3. Estructura del archivo, alcance y cobertura en base de datos",
        "",
    ]

    if wb:
        lines.extend(
            [
                f"- **Archivo analizado:** `{wb['file_path']}` (hoja `{wb['sheet_name']}`, formato `{wb['layout']}`; archivo original intacto en solo lectura).",
            ]
        )
        if wb["title_lines"]:
            lines.append(
                "- **Encabezados de la hoja:** " + " / ".join(wb["title_lines"])
            )
        lines.extend(
            [
                f"- **Organizacion del Excel:** **{len(wb['cargues'])} cargues (viajes por fecha y placa)** con **{wb['total_row_entries']} filas** en total, correspondientes a **{len(wb['unique_doc_numbers'])} documentos unicos**.",
                "- **Nota sobre la columna `TONELADAS` en el Excel:** aunque el titulo dice `TONELADAS`, los valores estan registrados en **kilogramos enteros** tomados de `AdmArticulos.ArticulosPeso`.",
                f"- **Facturas repetidas / partidas entre cargues:** **{len(wb['repeated_docs'])} facturas** aparecen mas de una vez en el Excel porque parte de la carga quedo `PENDIENTE` por peso o volumen para un viaje posterior (o se reasigno de camion). Para **no duplicar ventas ni margenes**, el total del mes cuenta cada factura **una sola vez**, y la tabla por cargue prorratea su venta, flete y peso segun los kilos despachados en cada viaje (las filas `PENDIENTE` sin kilos asignados quedan en `$0` de venta asignada).",
            ]
        )

    lines.extend(
        [
            f"- **Cobertura de cruce en BD:** **{cov['commercial_matched_banco_datos']}** documentos encontrados en `banco_datos`, "
            f"**{len(cov['commercial_matched_j3_only_lag'])}** solo en `J3System` (rezago ETL, calculados multiplicando `Cantidad × VentaSinIva` y `Cantidad × ValorCosto`), "
            f"**{len(cov['excluded_transfer_docs'])}** documentos excluidos por regla canonica (`TS` traslados internos), y **{len(cov['missing_docs'])}** no encontrados.",
            f"- **Canastas cliente+dia:** {s['baskets_count']} canastas unicas. "
            + (
                f"Se incluyeron {len(cov['extra_sister_docs_found'])} facturas hermanas del mismo cliente+dia."
                if cov["expand_same_day_baskets"]
                else (
                    "No hubo facturas comerciales adicionales fuera de lista."
                    if not cov["extra_sister_docs_found"]
                    else (
                        f"Se detectaron {len(cov['extra_sister_docs_found'])} facturas hermanas fuera del Excel "
                        f"({', '.join(str(x) for x in cov['extra_sister_docs_found'])}), "
                        f"de las cuales {len(cov.get('extra_sister_with_freight') or [])} tenian flete "
                        "(compras adicionales de mostrador/otros despachos; se mantuvo estricto el alcance del archivo)."
                    )
                )
            ),
            "- **Reconciliacion `banco_datos` vs `J3System` (`SubTotal - Descuento`):** "
            + (
                "0 diferencias mayores a $10 entre ambos sistemas."
                if not cov["reconciliation_diffs"]
                else f"{len(cov['reconciliation_diffs'])} facturas con diferencia > $10."
            ),
            f"- **Vendedores en la muestra (`banco_datos` vs `J3`):** en `banco_datos` ({cov['vendor_sb_counts']}); en `J3 InvVentas` ({cov['vendor_j3_counts']}). No se restringio al vendedor 095 porque el Excel consolida todos los despachos de la ruta.",
            f"- **Cobertura de pesos maestros (`AdmArticulos`):** **{cov['skus_with_weight']} de {cov['skus_total']} SKUs** tienen peso > 0 kg (los {cov['skus_total'] - cov['skus_with_weight']} sin peso suman {fmt_cop(cov['zero_weight_skus_sales'])}).",
        ]
    )

    if cov["excluded_transfer_docs"]:
        lines.extend(
            [
                "",
                "### Traslados internos excluidos de ventas (`TS` Sika Center / bodega)",
                "",
                "Por politica canonica (`TS`), estos traslados **no suman ventas ni utilidad comercial ($0)**, pero se contabilizan en peso fisico para dimensionar la ocupacion real del camion:",
                "",
                "| Documento | Fecha | Destino / Receptor | Items | Peso fisico (kg) |",
                "|---|---|---|---:|---:|",
            ]
        )
        for ex in cov["excluded_transfer_docs"]:
            lines.append(
                f"| `TS-{ex['doc_number']}` | {ex['fecha']} | {ex['tercero']} ({ex['ciudad']}) | {ex['n_items']} | {fmt_num(ex['physical_kg'], 1)} kg |"
            )

    if report["by_cargue"]:
        lines.extend(
            [
                "",
                "---",
                "",
                "## 4. Resultados por cargue (viaje) y comparativo de tarifa",
                "",
                "*(Cada factura comercial partida entre viajes se prorratea por kilos despachados para que la suma de los cargues coincida exactamente con el total unico del mes.)*",
                "",
                "| Cargue | Peso hoja (kg) | Traslado TS (kg) | Peso fis. com. (t) | Peso fact. (t) | Ventas netas | Util. antes (Rent.) | Flete cobrado | Tarifa rec. | Brecha vs tarifa | Costo prob. flete | Cubre costo | Rent. tras real | Rent. tras 4% |",
                "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for cg in report["by_cargue"]:
            lines.append(
                f"| {cg['label']} | {fmt_num(cg['sheet_kg'], 0)} | {fmt_num(cg['ts_kg'], 0)} | "
                f"{fmt_num(cg['physical_kg'] / 1000.0)} | {fmt_num(cg['billable_kg'] / 1000.0)} | "
                f"{fmt_cop(cg['ventas'])} | {fmt_cop(cg['utilidad_antes'])} ({fmt_pct(cg['rent_antes_pct'])}) | "
                f"{fmt_cop(cg['flete_cobrado'])} | {fmt_cop(cg['recommended_fee'])} | "
                f"{fmt_cop(cg['gap_recommended'])} | {fmt_cop(cg['carrier_cost_probable'])} | "
                f"{fmt_pct(cg['coverage_real_pct'])} | {fmt_pct(cg['rent_despues_real_pct'])} | {fmt_pct(cg['rent_despues_4pct'])} |"
            )
        lines.append(
            f"| **TOTAL PORTAFOLIO (100% deduplicado)** | **-** | **{fmt_num(s['excluded_physical_kg'], 0)}** | "
            f"**{fmt_num(s['physical_kg'] / 1000.0)}** | **{fmt_num(s['billable_kg'] / 1000.0)}** | "
            f"**{fmt_cop(s['ventas_netas'])}** | **{fmt_cop(s['utilidad_antes'])} ({fmt_pct(s['rent_antes_pct'])})** | "
            f"**{fmt_cop(s['flete_cobrado'])}** | **{fmt_cop(s['recommended_tariff_total'])}** | "
            f"**{fmt_cop(s['gap_billed_vs_recommended'])}** | **{fmt_cop(s['carrier_cost_probable'])}** | "
            f"**{fmt_pct(s['coverage_real_pct'])}** | **{fmt_pct(s['rent_despues_real_pct'])}** | **{fmt_pct(s['rent_despues_4pct'])}** |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 5. Flete cobrado vs tarifa recomendada por destino",
            "",
            "Tarifario base vigente: **Neiva urbana** `$45.000/t` (min. `$25.000`), **Resto del Huila** `$85.000/t` (min. `$35.000`), "
            "**Florencia** `$115.000/t` (min. `$45.000`), **El Doncello** `$135.000/t` (min. `$55.000`), "
            "**Puerto Rico** `$145.000/t` (min. `$60.000`), **San Vicente del Caguan** `$160.000/t` (min. `$70.000`), "
            f"mas minimo de **{fmt_cop(vol_cfg['long_item_min_fee_cop'])}** cuando el pedido incluye carga larga (>= 6 m). "
            "Destinos sin tarifa en esa tabla usan de forma **conservadora** el piso de Florencia (`$115.000/t`) y quedan marcados.",
            "",
            "| Destino (ciudad ERP) | Estado en tabla | Facturas | Peso bascula (t) | Peso fact. (t) | $/t fact. cobrado | Tarifa tabla (/t) | Flete cobrado | Tarifa recomendada | Diferencia | Costo probable | Cubre costo |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for d in report["by_destination"]:
        badge = (
            "Oficial"
            if d["tariff_status"] == "tarifa_oficial"
            else (
                "Neiva en cargue (revisar)"
                if d["tariff_status"] == "ciudad_fiscal_neiva_en_cargue"
                else "Sin tarifa (piso $115k/t)"
            )
        )
        lines.append(
            f"| {d['destination']} | {badge} | {d['docs']} | "
            f"{fmt_num(d['physical_kg'] / 1000.0)} | {fmt_num(d['billable_kg'] / 1000.0)} | "
            f"{fmt_cop(d['billed_per_billable_ton'])} | {fmt_cop(d['tariff_rate_per_ton'])} | "
            f"{fmt_cop(d['flete_cobrado'])} | {fmt_cop(d['recommended_fee'])} | "
            f"{fmt_cop(d['gap_recommended'])} | {fmt_cop(d['carrier_cost_probable'])} | {fmt_pct(d['coverage_real_pct'])} |"
        )

    cust_corr = report["correlations"].get("customer_weight_vs_net_rent")
    sku_corr = report["correlations"].get("sku_log_weight_vs_net_rent")
    lines.extend(
        [
            "",
            "---",
            "",
            "## 6. Rentabilidad segun peso por cliente y por producto",
            "",
            f"*(Correlacion peso vs rentabilidad neta: clientes `r = {fmt_num(cust_corr, 2) if cust_corr is not None else 'N/D'}`, "
            f"productos `r = {fmt_num(sku_corr, 2) if sku_corr is not None else 'N/D'}` — a mayor peso/volumen por peso vendido, mayor caida de margen.)*",
            "",
            "### 6.1 Resultado por cliente (ordenado por peso facturable)",
            "",
            "| Cliente | Destino | Facturas | Peso bascula (t) | Peso fact. (t) | Ventas / t fact. | Cobrado / t fact. | Rent. antes | Rent. tras 4% | Rent. tras costo real | Flete cobrado vs rec. |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
    )
    for c in report["by_customer"]:
        lines.append(
            f"| {c['cliente']} | {c['destination']} | {c['docs']} | "
            f"{fmt_num(c['physical_kg'] / 1000.0)} | {fmt_num(c['billable_kg'] / 1000.0)} | "
            f"{fmt_cop(c['ventas_per_billable_ton'])} | {fmt_cop(c['billed_per_billable_ton'])} | "
            f"{fmt_pct(c['rent_antes_pct'])} | {fmt_pct(c['rent_despues_4pct'])} | "
            f"{fmt_pct(c['rent_despues_real_pct'])} | {fmt_cop(c['flete_cobrado'])} vs {fmt_cop(c['recommended_fee'])} |"
        )

    lines.extend(
        [
            "",
            "### 6.2 Resultado por producto segun banda de peso facturable",
            "",
            "| Banda de peso facturable (SKU) | SKUs | Peso fact. (kg) | Ventas totales | Ganancia / kg | Flete Florencia (% venta) | Rent. antes | Rent. tras flete Florencia |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for wb_row in report["weight_bands"]:
        lines.append(
            f"| {wb_row['band']} | {wb_row['sku_count']} | {fmt_num(wb_row['billable_kg'], 1)} | "
            f"{fmt_cop(wb_row['ventas'])} | {fmt_cop(wb_row['util_per_kg'])}/kg | "
            f"{fmt_pct(wb_row['freight_florencia_pct'], 2)} | {fmt_pct(wb_row['rent_antes_pct'])} | "
            f"{fmt_pct(wb_row['rent_despues_florencia_pct'])} |"
        )

    if report["volumetric_skus"]:
        lines.extend(
            [
                "",
                "### 6.3 Productos con salto por volumen (peso facturable > peso bascula)",
                "",
                "| Codigo | Producto | Cant. | Peso bascula (kg) | Peso facturable (kg) | Diferencia volumen | Regla aplicada |",
                "|---|---|---:|---:|---:|---:|---|",
            ]
        )
        for v in report["volumetric_skus"][:20]:
            lines.append(
                f"| `{v['sku_code']}` | {v['sku_name']} | {fmt_num(v['qty'], 0)} | "
                f"{fmt_num(v['physical_kg'], 1)} | {fmt_num(v['billable_kg'], 1)} | "
                f"+{fmt_num(v['vol_uplift_kg'], 1)} | {v['vol_methods']} |"
            )

    if report["heavy_low_margin"]:
        lines.extend(
            [
                "",
                "### 6.4 Productos pesados o voluminosos con margen estrecho (riesgo de perdida si se regala el flete)",
                "",
                "| Codigo | Producto | Peso fact. (kg) | Ganancia / kg | Rent. antes | Rent. tras flete destino |",
                "|---|---|---:|---:|---:|---:|",
            ]
        )
        for h in report["heavy_low_margin"][:15]:
            lines.append(
                f"| `{h['sku_code']}` | {h['sku_name']} | {fmt_num(h['billable_kg'], 1)} | "
                f"{fmt_cop(h['util_per_billable_kg'])}/kg | {fmt_pct(h['rent_antes_pct'])} | "
                f"{fmt_pct(h['rent_despues_dest_pct'])} |"
            )

    if report["light_high_margin"]:
        lines.extend(
            [
                "",
                "### 6.5 Productos livianos de alto valor (inmunes al flete, ventas >= $300k)",
                "",
                "| Codigo | Producto | Peso fact. (kg) | Ganancia / kg | Rent. antes | Rent. tras flete destino |",
                "|---|---|---:|---:|---:|---:|",
            ]
        )
        for l_item in report["light_high_margin"][:10]:
            lines.append(
                f"| `{l_item['sku_code']}` | {l_item['sku_name']} | {fmt_num(l_item['billable_kg'], 1)} | "
                f"{fmt_cop(l_item['util_per_billable_kg'])}/kg | {fmt_pct(l_item['rent_antes_pct'])} | "
                f"{fmt_pct(l_item['rent_despues_dest_pct'])} |"
            )

    if report["suspected_weight_anomalies"] or report["zero_weight_skus"]:
        lines.extend(
            [
                "",
                "### 6.6 Alertas de calidad de datos en pesos maestros (`AdmArticulos`)",
                "",
            ]
        )
        for a in report["suspected_weight_anomalies"]:
            lines.append(
                f"- **Posible peso errado (`$/kg` muy bajo):** `{a['sku_code']}` {a['sku_name']} — "
                f"figura con **{fmt_num(a['unit_weight_kg'], 2)} kg/u** ({fmt_num(a['physical_kg'], 1)} kg en {fmt_num(a['qty'], 0)} u, "
                f"solo {fmt_cop(a['value_per_physical_kg'])}/kg de venta)."
            )
        if report["zero_weight_skus"]:
            lines.append(
                f"- **Articulos en 0 kg:** {len(report['zero_weight_skus'])} SKUs sin peso cargado en `AdmArticulos` "
                f"(ventas {fmt_cop(cov['zero_weight_skus_sales'])})."
            )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 7. Recomendaciones accionables",
            "",
        ]
    )
    for i, rec in enumerate(report["recommendations"], 1):
        lines.append(f"{i}. {rec}")

    lines.extend(
        [
            "",
            "---",
            "",
            "## 8. Metodologia y salvedades",
            "",
            f"- **Estandar volumetrico:** `400 kg/m³` terrestre Colombia; tanques/bebederos/comederos = `Litros × 0,92 kg` suelto "
            f"(`Litros ÷ 1.000 × {fmt_num(vol_cfg['tank_space_factor'], 1)} × {fmt_num(vol_cfg['density_kg_per_m3'], 0)}`), "
            f"`+{fmt_num(vol_cfg['tank_nesting_increment'] * 100, 0)}%` por unidad adicional en arrume sin tapa (maximo {vol_cfg['tank_max_stack']} por pila); "
            'sanitarios `98,4 kg/u`, carretillas `56 kg/u`, cielo raso PVC `6,43 kg/u`; tuberia hueca >= 100 mm (4") cubicada por `diametro² × 6 m × 400 kg/m³`.',
            "- **Regla J3 y exclusiones:** cualquier factura leida desde `J3System.dbo.InvVentasDetalle` multiplica precios unitarios por `Cantidad`. "
            f"Los documentos con codigo en `{', '.join(meta['excluded_codes'])}` (como los `TS` de Sika Center) se excluyen de ventas comerciales.",
            "- **Salvedad de direcciones fiscales:** `banco_datos.ciudad` y `AdmTerceros.CiudadID` guardan la ciudad tributaria del cliente, "
            "no necesariamente el punto de descarga. Destinos fuera de la tabla base (p. ej. Cartagena del Chaira, El Paujil, Belen, Curillo o clientes "
            "facturados a Ibague/Cali/Puerto Alegria/Neiva dentro de un cargue Caqueta) se marcan para verificacion operativa y se costean al piso conservador.",
            "",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Self-contained HTML Renderer (Depotru Editorial Design)
# ---------------------------------------------------------------------------


def _esc(val: Any) -> str:
    text = str(val if val is not None else "")
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_CODE_RE = re.compile(r"`([^`]+)`")


def _inline_markup(val: Any) -> str:
    """Escape text, then render ``**bold**`` and ``code`` as inline HTML."""
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", _esc(val))
    return _CODE_RE.sub(r"<code>\1</code>", escaped)


def render_html(report: dict[str, Any]) -> str:
    """Render self-contained editorial HTML matching Depotru report aesthetic."""
    s = report["summary"]
    cov = report["coverage"]
    meta = report["meta"]
    wb = report.get("workbook")

    # Visual bar helpers
    max_cargue_cost = max(
        [
            max(
                c["flete_cobrado"],
                c["recommended_fee"],
                c["carrier_cost_probable"],
                1.0,
            )
            for c in report["by_cargue"]
        ]
        or [1.0]
    )
    cargue_bars_html = []
    for cg in report["by_cargue"]:
        w_bill = min(100.0, cg["flete_cobrado"] / max_cargue_cost * 100.0)
        w_rec = min(100.0, cg["recommended_fee"] / max_cargue_cost * 100.0)
        cargue_bars_html.append(
            f"""
            <div class="barrow">
              <span><strong>{_esc(cg['label'])}</strong></span>
              <div>
                <div class="track" title="Recomendado: {fmt_cop(cg['recommended_fee'])}"><div class="fill muted" style="width:{w_rec:.1f}%"></div></div>
                <div class="track" style="margin-top:3px" title="Cobrado: {fmt_cop(cg['flete_cobrado'])}"><div class="fill {'warn' if cg['coverage_real_pct'] < 70 else ''}" style="width:{w_bill:.1f}%"></div></div>
              </div>
              <span class="n">{fmt_cop(cg['flete_cobrado'])}<br><small style="color:var(--muted)">rec {fmt_cop(cg['recommended_fee'])}</small></span>
            </div>"""
        )

    cargue_rows_html = []
    for cg in report["by_cargue"]:
        cls = (
            "danger"
            if cg["coverage_real_pct"] < 40
            else ("warn" if cg["coverage_real_pct"] < 75 else "ok")
        )
        cargue_rows_html.append(
            f"""<tr class="{cls}">
              <td><strong>{_esc(cg['label'])}</strong><br><small style="color:var(--muted)">{_esc(cg['top_destination'])}</small></td>
              <td class="n">{fmt_num(cg['sheet_kg'], 0)}</td>
              <td class="n">{fmt_num(cg['ts_kg'], 0)}</td>
              <td class="n">{fmt_num(cg['physical_kg'] / 1000.0)} t</td>
              <td class="n"><strong>{fmt_num(cg['billable_kg'] / 1000.0)} t</strong></td>
              <td class="n">{fmt_cop(cg['ventas'])}</td>
              <td class="n">{fmt_cop(cg['utilidad_antes'])}<br><small>{fmt_pct(cg['rent_antes_pct'])}</small></td>
              <td class="n">{fmt_cop(cg['flete_cobrado'])}</td>
              <td class="n">{fmt_cop(cg['recommended_fee'])}</td>
              <td class="n">{fmt_cop(cg['gap_recommended'])}</td>
              <td class="n">{fmt_cop(cg['carrier_cost_probable'])}<br><small>{fmt_pct(cg['coverage_real_pct'])}</small></td>
              <td class="n"><strong>{fmt_pct(cg['rent_despues_real_pct'])}</strong></td>
              <td class="n">{fmt_pct(cg['rent_despues_4pct'])}</td>
            </tr>"""
        )

    dest_rows_html = []
    for d in report["by_destination"]:
        badge = (
            '<span class="pill ok">Oficial</span>'
            if d["tariff_status"] == "tarifa_oficial"
            else (
                '<span class="pill warn">Neiva en cargue</span>'
                if d["tariff_status"] == "ciudad_fiscal_neiva_en_cargue"
                else '<span class="pill warn">Sin tarifa (piso $115k)</span>'
            )
        )
        dest_rows_html.append(
            f"""<tr>
              <td><strong>{_esc(d['destination'])}</strong><br>{badge}</td>
              <td class="n">{d['docs']}</td>
              <td class="n">{fmt_num(d['physical_kg'] / 1000.0)} t</td>
              <td class="n"><strong>{fmt_num(d['billable_kg'] / 1000.0)} t</strong></td>
              <td class="n">{fmt_cop(d['billed_per_billable_ton'])}</td>
              <td class="n">{fmt_cop(d['tariff_rate_per_ton'])}</td>
              <td class="n">{fmt_cop(d['flete_cobrado'])}</td>
              <td class="n">{fmt_cop(d['recommended_fee'])}</td>
              <td class="n">{fmt_cop(d['gap_recommended'])}</td>
              <td class="n">{fmt_cop(d['carrier_cost_probable'])}</td>
              <td class="n">{fmt_pct(d['coverage_real_pct'])}</td>
            </tr>"""
        )

    cust_rows_html = []
    for c in report["by_customer"][:35]:
        cls = (
            "danger"
            if c["rent_despues_real_pct"] < 5
            else ("warn" if c["flete_cobrado"] == 0 and c["billable_kg"] >= 200 else "")
        )
        cust_rows_html.append(
            f"""<tr class="{cls}">
              <td><strong>{_esc(c['cliente'])}</strong><br><small style="color:var(--muted)">{_esc(c['destination'])} ({c['docs']} fact.)</small></td>
              <td class="n">{fmt_num(c['physical_kg'] / 1000.0)} t</td>
              <td class="n"><strong>{fmt_num(c['billable_kg'] / 1000.0)} t</strong></td>
              <td class="n">{fmt_cop(c['ventas'])}</td>
              <td class="n">{fmt_cop(c['billed_per_billable_ton'])}</td>
              <td class="n">{fmt_pct(c['rent_antes_pct'])}</td>
              <td class="n">{fmt_pct(c['rent_despues_4pct'])}</td>
              <td class="n"><strong>{fmt_pct(c['rent_despues_real_pct'])}</strong></td>
              <td class="n">{fmt_cop(c['flete_cobrado'])} vs {fmt_cop(c['recommended_fee'])}</td>
            </tr>"""
        )

    band_rows_html = []
    for b in report["weight_bands"]:
        band_rows_html.append(
            f"""<tr>
              <td><strong>{_esc(b['band'])}</strong></td>
              <td class="n">{b['sku_count']}</td>
              <td class="n">{fmt_num(b['billable_kg'], 1)} kg</td>
              <td class="n">{fmt_cop(b['ventas'])}</td>
              <td class="n"><strong>{fmt_cop(b['util_per_kg'])}/kg</strong></td>
              <td class="n">{fmt_pct(b['freight_florencia_pct'], 2)}</td>
              <td class="n">{fmt_pct(b['rent_antes_pct'])}</td>
              <td class="n"><strong>{fmt_pct(b['rent_despues_florencia_pct'])}</strong></td>
            </tr>"""
        )

    heavy_rows_html = []
    for h in report["heavy_low_margin"][:15]:
        cls = "danger" if h["rent_despues_dest_pct"] < 0 else "warn"
        heavy_rows_html.append(
            f"""<tr class="{cls}">
              <td><code>{_esc(h['sku_code'])}</code> {_esc(h['sku_name'])}</td>
              <td class="n">{fmt_num(h['billable_kg'], 1)} kg</td>
              <td class="n">{fmt_cop(h['util_per_billable_kg'])}/kg</td>
              <td class="n">{fmt_pct(h['rent_antes_pct'])}</td>
              <td class="n"><strong>{fmt_pct(h['rent_despues_dest_pct'])}</strong></td>
            </tr>"""
        )

    vol_rows_html = []
    for v in report["volumetric_skus"][:15]:
        vol_rows_html.append(
            f"""<tr>
              <td><code>{_esc(v['sku_code'])}</code> {_esc(v['sku_name'])}</td>
              <td class="n">{fmt_num(v['qty'], 0)}</td>
              <td class="n">{fmt_num(v['physical_kg'], 1)} kg</td>
              <td class="n"><strong>{fmt_num(v['billable_kg'], 1)} kg</strong></td>
              <td class="n">+{fmt_num(v['vol_uplift_kg'], 1)} kg</td>
              <td>{_esc(v['vol_methods'])}</td>
            </tr>"""
        )

    recs_html = "".join(
        f"<li>{_inline_markup(r)}</li>" for r in report["recommendations"]
    )
    ts_html = ""
    if cov["excluded_transfer_docs"]:
        ts_rows = "".join(
            f"<tr><td><code>TS-{ex['doc_number']}</code></td><td>{_esc(ex['fecha'])}</td><td>{_esc(ex['tercero'])} ({_esc(ex['ciudad'])})</td><td class='n'>{ex['n_items']}</td><td class='n'>{fmt_num(ex['physical_kg'], 1)} kg</td></tr>"
            for ex in cov["excluded_transfer_docs"]
        )
        ts_html = f"""
        <div class="note warn">
          <strong>Traslados internos excluidos de ventas (<code>TS</code> Sika Center):</strong>
          {len(cov['excluded_transfer_docs'])} documentos suman $0 en ventas comerciales, pero ocuparon
          <strong>{fmt_num(s['excluded_physical_kg'] / 1000.0)} t</strong> reales en los camiones.
        </div>
        <div class="tblwrap"><table>
          <thead><tr><th>Documento</th><th>Fecha</th><th>Receptor</th><th class="n">Items</th><th class="n">Peso fisico</th></tr></thead>
          <tbody>{ts_rows}</tbody>
        </table></div>"""

    cargue_section = ""
    if report["by_cargue"]:
        cargue_section = f"""
        <section>
          <h2>Por cargue (viaje) — cobrado vs recomendado vs costo real</h2>
          <p class="meta">Barra gris = tarifa recomendada; barra verde/ambar = flete cobrado hoy. Las facturas partidas se prorratean por kilos despachados para evitar doble conteo.</p>
          <div class="bars">{''.join(cargue_bars_html)}</div>
          <div class="tblwrap">
            <table>
              <thead><tr>
                <th>Cargue</th><th class="n">Hoja (kg)</th><th class="n">TS (kg)</th>
                <th class="n">Bascula</th><th class="n">Facturable</th><th class="n">Ventas netas</th>
                <th class="n">Util. antes</th><th class="n">Flete cobrado</th><th class="n">Tarifa rec.</th>
                <th class="n">Brecha</th><th class="n">Costo prob.</th><th class="n">Rent. real</th><th class="n">Rent. 4%</th>
              </tr></thead>
              <tbody>{''.join(cargue_rows_html)}</tbody>
            </table>
          </div>
        </section>"""

    return f"""<!DOCTYPE html>
<html lang="es-CO">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{_esc(meta['title'])}</title>
  <style>
    :root {{
      --bg: #f7f6f3; --paper: #fff; --ink: #1a1a1a; --muted: #5c5c5c;
      --line: #ddd8d0; --accent: #1f4d3a; --soft: #e8f0eb;
      --warn: #8a5a00; --warn-bg: #fff6e5; --danger: #8b1e1e; --danger-bg: #f8eaea;
    }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; font-family: "Source Serif 4", Palatino, Georgia, serif; color: var(--ink); background: var(--bg); line-height: 1.55; font-size: 15px; }}
    .wrap {{ max-width: 1120px; margin: 0 auto; padding: 28px 18px 56px; }}
    .hero, section {{ background: var(--paper); border: 1px solid var(--line); padding: 20px 22px; margin-bottom: 16px; }}
    .eyebrow {{ font-family: "IBM Plex Sans", system-ui, sans-serif; font-size: 12px; letter-spacing: .07em; text-transform: uppercase; color: var(--muted); margin: 0 0 6px; }}
    h1 {{ font-size: 1.65rem; margin: 0 0 8px; color: var(--accent); font-weight: 600; }}
    h2 {{ font-size: 1.15rem; margin: 0 0 10px; color: var(--accent); }}
    h3 {{ font-size: 0.98rem; margin: 16px 0 8px; }}
    .meta {{ font-family: "IBM Plex Sans", system-ui, sans-serif; font-size: .88rem; color: var(--muted); margin: 0; }}
    .pills {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }}
    .pill {{ font-family: "IBM Plex Sans", system-ui, sans-serif; font-size: 11px; padding: 3px 9px; border: 1px solid var(--line); background: var(--bg); display: inline-block; }}
    .pill.ok {{ background: var(--soft); color: var(--accent); }}
    .pill.warn {{ background: var(--warn-bg); color: var(--warn); }}
    .kpis {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 12px; }}
    .kpi {{ background: var(--paper); border: 1px solid var(--line); padding: 12px 14px; }}
    .kpi .l {{ font-family: "IBM Plex Sans", system-ui, sans-serif; font-size: 11px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); margin: 0 0 4px; }}
    .kpi .v {{ font-family: "IBM Plex Sans", system-ui, sans-serif; font-size: 1.05rem; font-weight: 600; margin: 0; font-variant-numeric: tabular-nums; }}
    .kpi.hi {{ background: var(--soft); }}
    .kpi.hi .v {{ color: var(--accent); }}
    .kpi.warn {{ background: var(--warn-bg); }}
    .kpi.danger {{ background: var(--danger-bg); }}
    .note {{ font-family: "IBM Plex Sans", system-ui, sans-serif; font-size: .88rem; padding: 10px 14px; border-left: 3px solid var(--accent); background: var(--soft); margin: 10px 0; }}
    .note.warn {{ border-left-color: var(--warn); background: var(--warn-bg); }}
    table {{ width: 100%; border-collapse: collapse; font-family: "IBM Plex Sans", system-ui, sans-serif; font-size: .79rem; margin: 8px 0 10px; }}
    th, td {{ border-bottom: 1px solid var(--line); padding: 6px 7px; text-align: left; vertical-align: top; }}
    th {{ font-size: 10px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); background: var(--bg); }}
    td.n, th.n {{ text-align: right; font-variant-numeric: tabular-nums; }}
    tr.ok td {{ background: #f3f8f5; }}
    tr.warn td {{ background: var(--warn-bg); }}
    tr.danger td {{ background: var(--danger-bg); }}
    .tblwrap {{ overflow-x: auto; }}
    .bars {{ display: grid; gap: 8px; margin: 12px 0 16px; font-family: "IBM Plex Sans", system-ui, sans-serif; font-size: .8rem; }}
    .barrow {{ display: grid; grid-template-columns: 220px 1fr 135px; align-items: center; gap: 10px; }}
    .track {{ height: 9px; background: #ece8e0; }}
    .fill {{ height: 100%; background: var(--accent); }}
    .fill.warn {{ background: #b7791f; }}
    .fill.muted {{ background: #7f8c8d; }}
    ul {{ padding-left: 20px; }}
    li {{ margin-bottom: 6px; }}
    @media (max-width: 820px) {{ .kpis {{ grid-template-columns: 1fr 1fr; }} .barrow {{ grid-template-columns: 130px 1fr 90px; }} }}
    @media print {{ body {{ background: #fff; font-size: 10pt; }} .wrap {{ padding: 0; max-width: none; }} .hero, section, .kpi {{ break-inside: avoid; }} }}
  </style>
</head>
<body>
  <div class="wrap">
    <header class="hero">
      <p class="eyebrow">Depotru · Analisis estandar de flete y rentabilidad · {_esc(meta['generated_at'])}</p>
      <h1>{_esc(meta['title'])}</h1>
      <p class="meta">
        {s['commercial_docs']} facturas comerciales ({s['baskets_count']} entregas cliente+dia, {s['customers_count']} clientes)
        {f"· {len(report['by_cargue'])} cargues" if report['by_cargue'] else ""}
        · Exclusiones canonicas: <code>{_esc(', '.join(meta['excluded_codes']))}</code>
      </p>
      <div class="pills">
        <span class="pill ok">Ventas netas: {fmt_cop(s['ventas_netas'])}</span>
        <span class="pill warn">Peso: {fmt_num(s['physical_kg'] / 1000.0)} t bascula -> {fmt_num(s['billable_kg'] / 1000.0)} t facturables</span>
        <span class="pill ok">Cobertura real actual: {fmt_pct(s['coverage_real_pct'])}</span>
        <span class="pill ok">Cobertura tarifa rec.: {fmt_pct(s['recommended_coverage_real_pct'])}</span>
      </div>
    </header>

    <div class="kpis">
      <div class="kpi hi"><p class="l">Ventas netas totales</p><p class="v">{fmt_cop(s['ventas_netas'])}</p></div>
      <div class="kpi"><p class="l">Utilidad antes de flete</p><p class="v">{fmt_cop(s['utilidad_antes'])} ({fmt_pct(s['rent_antes_pct'])})</p></div>
      <div class="kpi warn"><p class="l">Costo probable transporte</p><p class="v">{fmt_cop(s['carrier_cost_probable'])} ({fmt_pct(s['carrier_cost_pct_sales'], 2)})</p></div>
      <div class="kpi danger"><p class="l">Cobrado vs costo real</p><p class="v">{fmt_cop(s['flete_cobrado'])} ({fmt_pct(s['coverage_real_pct'])})</p></div>
    </div>
    <div class="kpis">
      <div class="kpi hi"><p class="l">Utilidad tras costo real</p><p class="v">{fmt_cop(s['utilidad_despues_real'])} ({fmt_pct(s['rent_despues_real_pct'])})</p></div>
      <div class="kpi"><p class="l">Utilidad tras regla 4%</p><p class="v">{fmt_cop(s['utilidad_despues_4pct'])} ({fmt_pct(s['rent_despues_4pct'])})</p></div>
      <div class="kpi hi"><p class="l">Recaudo tarifa recomendada</p><p class="v">{fmt_cop(s['recommended_tariff_total'])} (+{fmt_cop(s['additional_revenue_with_recommended'])})</p></div>
      <div class="kpi"><p class="l">Peso facturable total</p><p class="v">{fmt_num(s['billable_kg'] / 1000.0)} t ({fmt_num(s['physical_kg'] / 1000.0)} t fis.)</p></div>
    </div>

    <section>
      <h2>Glosario y cobertura de base de datos</h2>
      <div class="note">
        <strong>Regla de volumen:</strong> <code>400 kg/m³</code>; tanques/bebederos = <code>Litros × 0,92 kg</code> suelto y <code>+21%</code> por unidad adicional en arrume sin tapa (max. 10); sanitarios <code>98,4 kg/u</code>; carretillas <code>56 kg/u</code>; cielo raso <code>6,43 kg/u</code>; tuberia &gt;= 4" por <code>d² × 6 m × 400</code>.
      </div>
      <p class="meta">
        Cobertura: {cov['commercial_matched_banco_datos']} en <code>banco_datos</code> · {len(cov['commercial_matched_j3_only_lag'])} solo J3 (multiplicado por cantidad) · {len(cov['excluded_transfer_docs'])} excluidos (<code>TS</code>) · {len(cov['missing_docs'])} faltantes.
        {f"Archivo: <code>{_esc(wb['file_path'])}</code> ({len(wb['cargues'])} bloques, {len(wb['repeated_docs'])} facturas repetidas/partidas deduplicadas)." if wb else ""}
      </p>
      {ts_html}
    </section>

    {cargue_section}

    <section>
      <h2>Tarifa cobrada vs recomendada por destino</h2>
      <div class="tblwrap">
        <table>
          <thead><tr>
            <th>Destino</th><th class="n">Fact.</th><th class="n">Bascula</th><th class="n">Facturable</th>
            <th class="n">Cobrado/t</th><th class="n">Tarifa/t</th><th class="n">Flete cobrado</th>
            <th class="n">Recomendado</th><th class="n">Diferencia</th><th class="n">Costo prob.</th><th class="n">Cubre</th>
          </tr></thead>
          <tbody>{''.join(dest_rows_html)}</tbody>
        </table>
      </div>
    </section>

    <section>
      <h2>Rentabilidad vs peso por cliente (top 35 por peso facturable)</h2>
      <div class="tblwrap">
        <table>
          <thead><tr>
            <th>Cliente / Destino</th><th class="n">Bascula</th><th class="n">Facturable</th>
            <th class="n">Ventas</th><th class="n">Cobrado/t</th><th class="n">Rent. antes</th>
            <th class="n">Tras 4%</th><th class="n">Tras real</th><th class="n">Flete vs rec.</th>
          </tr></thead>
          <tbody>{''.join(cust_rows_html)}</tbody>
        </table>
      </div>
    </section>

    <section>
      <h2>Rentabilidad por peso de producto y alertas de margen</h2>
      <div class="tblwrap">
        <table>
          <thead><tr>
            <th>Banda de peso facturable</th><th class="n">SKUs</th><th class="n">Peso fact.</th>
            <th class="n">Ventas</th><th class="n">Ganancia/kg</th><th class="n">Flete Florencia %</th>
            <th class="n">Rent. antes</th><th class="n">Tras Florencia</th>
          </tr></thead>
          <tbody>{''.join(band_rows_html)}</tbody>
        </table>
      </div>
      {"<h3>Productos con mayor salto volumetrico</h3><div class='tblwrap'><table><thead><tr><th>Producto</th><th class='n'>Cant.</th><th class='n'>Bascula</th><th class='n'>Facturable</th><th class='n'>+Volumen</th><th>Metodo</th></tr></thead><tbody>" + "".join(vol_rows_html) + "</tbody></table></div>" if vol_rows_html else ""}
      {"<h3>Productos pesados o voluminosos con menor rentabilidad tras flete</h3><div class='tblwrap'><table><thead><tr><th>Producto</th><th class='n'>Facturable</th><th class='n'>Ganancia/kg</th><th class='n'>Rent. antes</th><th class='n'>Rent. tras flete</th></tr></thead><tbody>" + "".join(heavy_rows_html) + "</tbody></table></div>" if heavy_rows_html else ""}
    </section>

    <section>
      <h2>Recomendaciones accionables</h2>
      <ul>{recs_html}</ul>
    </section>
  </div>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Optional Excel (.xlsx) Export
# ---------------------------------------------------------------------------


def export_xlsx(report: dict[str, Any], output_path: str | Path) -> Path:
    """Write multi-sheet analytical workbook for sharing and audit."""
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
        for r in rows:
            ws.append(r)
        for col_i in range(1, len(headers) + 1):
            col_letter = get_column_letter(col_i)
            max_len = max(
                len(str(ws.cell(r_i, col_i).value or ""))
                for r_i in range(1, min(ws.max_row, 80) + 1)
            )
            ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 46)

    # Default sheet -> Resumen
    ws0 = wb.active
    ws0.title = "Resumen"
    s = report["summary"]
    ws0.append(["Metrica", "Valor"])
    ws0.cell(1, 1).fill = header_fill
    ws0.cell(1, 1).font = header_font
    ws0.cell(1, 2).fill = header_fill
    ws0.cell(1, 2).font = header_font
    for k, v in s.items():
        if isinstance(v, float):
            cell_val: Any = round(v, 2)
        elif isinstance(v, (list, tuple, set)):
            cell_val = ", ".join(str(x) for x in v)
        else:
            cell_val = v
        ws0.append([k, cell_val])
    ws0.column_dimensions["A"].width = 36
    ws0.column_dimensions["B"].width = 22

    if report["by_cargue"]:
        _write_sheet(
            "Por_Cargue",
            [
                "Cargue",
                "Fecha",
                "Vehiculo",
                "Hoja_kg",
                "TS_kg",
                "Fisico_kg",
                "Facturable_kg",
                "Ventas_netas",
                "Utilidad_antes",
                "Rent_antes_%",
                "Flete_cobrado",
                "Tarifa_recomendada",
                "Brecha_tarifa",
                "Costo_probable",
                "Cubre_costo_%",
                "Rent_despues_real_%",
                "Rent_despues_4_%",
            ],
            [
                [
                    c["label"],
                    c["fecha"],
                    c["vehiculo"],
                    round(c["sheet_kg"], 1),
                    round(c["ts_kg"], 1),
                    round(c["physical_kg"], 1),
                    round(c["billable_kg"], 1),
                    round(c["ventas"], 0),
                    round(c["utilidad_antes"], 0),
                    round(c["rent_antes_pct"], 2),
                    round(c["flete_cobrado"], 0),
                    round(c["recommended_fee"], 0),
                    round(c["gap_recommended"], 0),
                    round(c["carrier_cost_probable"], 0),
                    round(c["coverage_real_pct"], 2),
                    round(c["rent_despues_real_pct"], 2),
                    round(c["rent_despues_4pct"], 2),
                ]
                for c in report["by_cargue"]
            ],
        )

    _write_sheet(
        "Por_Destino",
        [
            "Destino",
            "Estado_Tabla",
            "Facturas",
            "Fisico_kg",
            "Facturable_kg",
            "Ventas",
            "Tarifa_ton",
            "Flete_cobrado",
            "Tarifa_recomendada",
            "Brecha",
            "Costo_probable",
            "Cubre_%",
        ],
        [
            [
                d["destination"],
                d["tariff_status"],
                d["docs"],
                round(d["physical_kg"], 1),
                round(d["billable_kg"], 1),
                round(d["ventas"], 0),
                round(d["tariff_rate_per_ton"], 0),
                round(d["flete_cobrado"], 0),
                round(d["recommended_fee"], 0),
                round(d["gap_recommended"], 0),
                round(d["carrier_cost_probable"], 0),
                round(d["coverage_real_pct"], 2),
            ]
            for d in report["by_destination"]
        ],
    )

    _write_sheet(
        "Por_Cliente",
        [
            "Cliente",
            "Destino",
            "Facturas",
            "Fisico_kg",
            "Facturable_kg",
            "Ventas",
            "Rent_antes_%",
            "Flete_cobrado",
            "Tarifa_recomendada",
            "Costo_probable",
            "Rent_despues_real_%",
            "Rent_despues_4_%",
        ],
        [
            [
                c["cliente"],
                c["destination"],
                c["docs"],
                round(c["physical_kg"], 1),
                round(c["billable_kg"], 1),
                round(c["ventas"], 0),
                round(c["rent_antes_pct"], 2),
                round(c["flete_cobrado"], 0),
                round(c["recommended_fee"], 0),
                round(c["carrier_cost_probable"], 0),
                round(c["rent_despues_real_pct"], 2),
                round(c["rent_despues_4pct"], 2),
            ]
            for c in report["by_customer"]
        ],
    )

    _write_sheet(
        "Volumetricos_y_Riesgo",
        [
            "SKU",
            "Producto",
            "Cant",
            "Fisico_kg",
            "Facturable_kg",
            "Salto_vol_kg",
            "Metodo",
            "Ventas",
            "Utilidad_antes",
            "Rent_antes_%",
            "Rent_despues_dest_%",
        ],
        [
            [
                v["sku_code"],
                v["sku_name"],
                v["qty"],
                round(v["physical_kg"], 1),
                round(v["billable_kg"], 1),
                round(v["vol_uplift_kg"], 1),
                v["vol_methods"],
                round(v["ventas"], 0),
                round(v["utilidad"], 0),
                round(v["rent_antes_pct"], 2),
                round(v["rent_despues_dest_pct"], 2),
            ]
            for v in report["volumetric_skus"]
        ],
    )

    wb.save(out)
    return out
