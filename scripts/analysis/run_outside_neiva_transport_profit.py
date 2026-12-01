#!/usr/bin/env python3
"""Outside-Neiva transport vs profit research (read-only) — methodology v2.1.

v2 fixes from adversarial review:
1. Report gross positive excess AND net (above − below default); no positive-only truncation as "transport".
2. Neiva placebo: same implied metrics inside Neiva; geo-attributable = outside − Neiva baseline.
3. AdmPrecios has no as-of history — document and avoid YoY transport-trend claims on current tariffs.
   ArticulosVenta fallback uses HistoriaAdmArticulos as-of when parseable.
4. Outside vendors (035/095/116/163) re-evaluated with corrected metrics; no overclaim of embedded freight.
5. Explicit freight kept separate; freight utilidad ≈ ventas expected when ValorCosto ≈ 0.
6. Canonical document exclusions; period 2025 + 2026 YTD.

v2.1 (remaining adversarial items):
7. Felipe deep-dive: near-Neiva city share, exclude Pereira, excess buckets by % over default.
8. Manager-report filter sensitivity (own-company + cemento/bolsas/corte).
9. Placebo for non-outside vendors (style vs geography confound).
10. Product margin excluding explicit freight; PreciosIncremento declared; HTML dashboard export.

Outside Neiva = ``banco_datos.ciudad`` NOT LIKE ``%NEIVA%`` (customer master city, not delivery).
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import statistics
from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import dotenv

from business_analyzer.analysis.manager_report.helpers import (
    EXCLUDED_CUSTOMERS,
    is_excluded_product,
)
from business_analyzer.core.database import Database
from depotru_kernel.documents import (
    CANONICAL_EXCLUDED_DOCUMENT_CODES,
    excluded_document_sql_in_list,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_YEARS = (2025, 2026)
OUTSIDE_VENDORS = {
    "095": "DANIEL ENRIQUE CAICEDO",
    "035": "OSCAR IVAN POLANIA GARCIA",
    "116": "FELIPE RAMIREZ",
    "163": "BETSY GUZMAN",
}
REFUSED_TARIFF_ID = 6  # 006 AL COSTO — not a sell price
FREIGHT_SKU_PREFIXES = ("008050", "011001")
METHODOLOGY_VERSION = "v2.1"
# Adversarial F3: Felipe "fuera" concentrated in near-Neiva corridor with $0 explicit freight.
FELIPE_NEAR_NEIVA_CITIES = frozenset(
    {
        "PALERMO",
        "CAMPOALEGRE",
        "RIVERA",
        "SANTA MARIA",
        "HOBO",
    }
)

# SQL Server Fecha strings may use Spanish or English month abbreviations.
_MONTH_MAP = {
    "JAN": 1,
    "ENE": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "ABR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "AGO": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
    "DIC": 12,
}


def _f(x: Any) -> float:
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def _cop(n: float) -> str:
    sign = "-" if n < 0 else ""
    return sign + "$" + f"{abs(int(round(n))):,}".replace(",", ".")


def _pct(num: float, den: float) -> float:
    if den == 0:
        return 0.0
    return 100.0 * num / den


def _round_money(n: float) -> float:
    return round(n, 2)


def _pp(rate_a: float, rate_b: float) -> float:
    """Percentage-point difference between two percent rates."""
    return round(rate_a - rate_b, 4)


def parse_j3_fecha(raw: Any) -> datetime | None:
    """Parse J3 Fecha (datetime/date) or nvarchar like 'Nov 27 2026  9:09AM'."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw
    if isinstance(raw, date):
        return datetime(raw.year, raw.month, raw.day)
    s = str(raw).strip()
    if not s:
        return None
    # ISO / ODBC date strings from drivers
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[:19], fmt)
        except ValueError:
            pass
    parts = s.replace(",", " ").split()
    if len(parts) < 3:
        return None
    mon = _MONTH_MAP.get(parts[0][:3].upper())
    if mon is None:
        return None
    try:
        day = int(parts[1])
        year = int(parts[2])
    except ValueError:
        return None
    hour, minute = 0, 0
    if len(parts) >= 4:
        t = parts[3].upper().replace(".", "")
        ampm = ""
        if t.endswith("AM") or t.endswith("PM"):
            ampm = t[-2:]
            t = t[:-2]
        try:
            if ":" in t:
                hh, mm = t.split(":", 1)
                hour, minute = int(hh or 0), int(mm or 0)
            elif t:
                hour = int(t)
        except ValueError:
            hour, minute = 0, 0
        if ampm == "PM" and hour < 12:
            hour += 12
        if ampm == "AM" and hour == 12:
            hour = 0
    try:
        return datetime(year, mon, day, hour, minute)
    except ValueError:
        return None


def is_freight_line(sku: str, nombre: str) -> bool:
    code = (sku or "").strip()
    name = (nombre or "").upper()
    if any(code.startswith(p) for p in FREIGHT_SKU_PREFIXES):
        return True
    return "TRANSPORTE" in name or "FLETE" in name


def zone_of(ciudad: str) -> str:
    if "NEIVA" in (ciudad or "").strip().upper():
        return "neiva"
    return "outside"


def _norm_city(ciudad: str) -> str:
    s = (ciudad or "").strip().upper()
    for a, b in (
        ("Á", "A"),
        ("É", "E"),
        ("Í", "I"),
        ("Ó", "O"),
        ("Ú", "U"),
        ("Ü", "U"),
        ("Ñ", "N"),
    ):
        s = s.replace(a, b)
    return s


def _is_own_company(name: str) -> bool:
    n = " ".join((name or "").strip().upper().split())
    return n in EXCLUDED_CUSTOMERS or n.startswith("DEPOSITO TRUJILLO")


def _manager_excluded_product(nombre: str, freight: bool) -> bool:
    """Manager non-sellable filter; freight already separated — skip transporte keyword double-hit."""
    if freight:
        return False
    return bool(is_excluded_product(nombre or ""))


def _excess_bucket_key(excess_unit: float, default_unit: float) -> str:
    if default_unit <= 0 or excess_unit <= 0:
        return "n/a"
    pct = 100.0 * excess_unit / default_unit
    if pct <= 2:
        return "le_2pct"
    if pct <= 10:
        return "gt2_le10pct"
    if pct <= 30:
        return "gt10_le30pct"
    return "gt30pct"


def load_price_refs(
    db: Database,
) -> tuple[
    dict[str, dict[str, Any]],
    dict[int, int],
    dict[tuple[int, int], float],
    dict[str, Any],
]:
    """Return articulos, cust_tariff, prices (MAX for dups), venta history meta."""
    j3 = db.get_j3system_connection()
    cur = j3.cursor(as_dict=True)

    cur.execute(
        """
        SELECT ArticulosID,
               LTRIM(RTRIM(ArticulosCodigo)) AS sku,
               CAST(ArticulosVenta AS FLOAT) AS venta
        FROM J3System.dbo.AdmArticulos
        WHERE ArticulosCodigo IS NOT NULL
        """
    )
    articulos: dict[str, dict[str, Any]] = {}
    for row in cur:
        sku = (row["sku"] or "").strip()
        if not sku:
            continue
        articulos[sku] = {
            "id": int(row["ArticulosID"]),
            "venta": float(row["venta"] or 0),
        }

    cur.execute(
        """
        SELECT TercerosID, TarifasID
        FROM J3System.dbo.AdmTerceros
        WHERE TarifasID IS NOT NULL AND TarifasID <> 0
        """
    )
    cust_tariff = {
        int(r["TercerosID"]): int(r["TarifasID"])
        for r in cur
        if r["TercerosID"] is not None
    }

    # Deterministic: MAX when duplicate (TarifasID, ArticulosID) keys exist.
    cur.execute(
        """
        SELECT TarifasID, ArticulosID, MAX(CAST(PreciosValor AS FLOAT)) AS precio
        FROM J3System.dbo.AdmPrecios
        WHERE Cantidad = 0
          AND PreciosValor IS NOT NULL
          AND PreciosValor > 0
        GROUP BY TarifasID, ArticulosID
        """
    )
    prices: dict[tuple[int, int], float] = {
        (int(row["TarifasID"]), int(row["ArticulosID"])): float(row["precio"])
        for row in cur
    }

    # ArticulosVenta as-of from HistoriaAdmArticulos (tariff prices have no history).
    cur.execute(
        """
        SELECT ArticulosID, Fecha,
               CAST(PrecioVenta AS FLOAT) AS pv,
               CAST(PrecioVenta_New AS FLOAT) AS pv_new
        FROM J3System.dbo.HistoriaAdmArticulos
        WHERE PrecioVenta_New IS NOT NULL
          AND (PrecioVenta IS NULL OR PrecioVenta <> PrecioVenta_New)
        """
    )
    # art_id -> sorted list of (ts, precio_new)
    venta_history: dict[int, list[tuple[datetime, float]]] = defaultdict(list)
    hist_rows = 0
    hist_parsed = 0
    for row in cur:
        hist_rows += 1
        ts = parse_j3_fecha(row["Fecha"])
        if ts is None:
            continue
        hist_parsed += 1
        venta_history[int(row["ArticulosID"])].append((ts, float(row["pv_new"])))

    for art_id, events in venta_history.items():
        events.sort(key=lambda x: x[0])
        # Deduplicate same-timestamp: keep last
        dedup: list[tuple[datetime, float]] = []
        for ts, px in events:
            if dedup and dedup[-1][0] == ts:
                dedup[-1] = (ts, px)
            else:
                dedup.append((ts, px))
        venta_history[art_id] = dedup

    # Index by sku for resolve
    venta_hist_by_sku: dict[str, list[tuple[datetime, float]]] = {}
    for sku, meta in articulos.items():
        hist_events = venta_history.get(int(meta["id"]))
        if hist_events:
            venta_hist_by_sku[sku] = hist_events

    hist_meta = {
        "historia_price_change_rows": hist_rows,
        "historia_fecha_parsed": hist_parsed,
        "skus_with_venta_history": len(venta_hist_by_sku),
        "admprecios_has_asof": False,
        "admprecios_note": (
            "AdmPrecios has no date column; customer-tariff defaults are CURRENT "
            "catalog only. Do not treat YoY implied-transport changes as transport trends."
        ),
        "articulos_venta_asof": (
            "HistoriaAdmArticulos PrecioVenta_New used when fallback source is "
            "ArticulosVenta and sale Fecha parses; else current ArticulosVenta."
        ),
    }

    j3.close()
    # Attach history onto articulos dict via side channel returned separately
    return (
        articulos,
        cust_tariff,
        prices,
        {
            **hist_meta,
            "_venta_hist_by_sku": venta_hist_by_sku,
        },
    )


def resolve_default_unit(
    sku: str,
    terceros_id: Any,
    sale_fecha: Any,
    articulos: dict[str, dict[str, Any]],
    cust_tariff: dict[int, int],
    prices: dict[tuple[int, int], float],
    venta_hist_by_sku: dict[str, list[tuple[datetime, float]]],
) -> tuple[float | None, str, int | None]:
    """Customer tariff (current) if present; else ArticulosVenta as-of / current.

    Returns (unit, source, tarifas_id_or_none).
    """
    art = articulos.get((sku or "").strip())
    if not art:
        return None, "missing_sku", None

    tarifas_id: int | None = None
    if terceros_id is not None:
        try:
            tid = int(terceros_id)
        except (TypeError, ValueError):
            tid = None
        if tid is not None:
            tf = cust_tariff.get(tid)
            if tf and tf != REFUSED_TARIFF_ID:
                tarifas_id = tf
                tariff_price = prices.get((tf, art["id"]))
                if tariff_price and tariff_price > 0:
                    return tariff_price, "customer_tariff_current", tarifas_id

    # ArticulosVenta as-of if history available
    events = venta_hist_by_sku.get((sku or "").strip())
    sale_ts = parse_j3_fecha(sale_fecha)
    if events and sale_ts is not None:
        times = [e[0] for e in events]
        idx = bisect_right(times, sale_ts) - 1
        if idx >= 0:
            px = events[idx][1]
            if px and px > 0:
                return px, "articulos_venta_asof", tarifas_id

    venta = art["venta"]
    if venta and venta > 0:
        return venta, "articulos_venta_current", tarifas_id
    return None, "price_missing", tarifas_id


def empty_bucket() -> dict[str, Any]:
    return {
        "lines": 0,
        "ventas": 0.0,
        "costo": 0.0,
        "utilidad": 0.0,
        "freight_lines": 0,
        "freight_ventas": 0.0,
        "freight_costo": 0.0,
        "freight_utilidad": 0.0,
        "product_lines": 0,
        "product_ventas": 0.0,
        "product_utilidad": 0.0,
        # v2 excess decomposition (was positive-only "implied_transport")
        "excess_positive": 0.0,
        "excess_negative": 0.0,
        "excess_net": 0.0,
        "excess_positive_lines": 0,
        "excess_negative_lines": 0,
        "default_source_tariff": 0,
        "default_source_venta_asof": 0,
        "default_source_venta_current": 0,
        "default_source_missing": 0,
    }


def finalize_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    out = {
        k: (_round_money(v) if isinstance(v, float) else v) for k, v in bucket.items()
    }
    out["margen_pct"] = round(_pct(bucket["utilidad"], bucket["ventas"]), 2)
    out["freight_share_of_ventas_pct"] = round(
        _pct(bucket["freight_ventas"], bucket["ventas"]), 2
    )
    out["excess_positive_share_of_product_ventas_pct"] = round(
        _pct(bucket["excess_positive"], bucket["product_ventas"]), 2
    )
    out["excess_net_share_of_product_ventas_pct"] = round(
        _pct(bucket["excess_net"], bucket["product_ventas"]), 2
    )
    # Explicit freight margin — expected ≈100% when ValorCosto≈0 on freight SKUs
    out["freight_margen_pct"] = round(
        _pct(bucket["freight_utilidad"], bucket["freight_ventas"]), 2
    )
    # Legacy alias kept for readers comparing to v1 (gross positive only)
    out["implied_transport_gross_positive"] = out["excess_positive"]
    out["implied_transport_net"] = out["excess_net"]
    return out


def _apply_placebo(outside: dict[str, Any], neiva: dict[str, Any]) -> dict[str, Any]:
    """Geo-attributable excess = outside − Neiva baseline rate × outside product ventas."""
    o_prod = outside.get("product_ventas", 0.0) or 0.0
    n_prod = neiva.get("product_ventas", 0.0) or 0.0
    o_pos = outside.get("excess_positive", 0.0) or 0.0
    n_pos = neiva.get("excess_positive", 0.0) or 0.0
    o_net = outside.get("excess_net", 0.0) or 0.0
    n_net = neiva.get("excess_net", 0.0) or 0.0

    o_pos_rate = _pct(o_pos, o_prod)
    n_pos_rate = _pct(n_pos, n_prod)
    o_net_rate = _pct(o_net, o_prod)
    n_net_rate = _pct(n_net, n_prod)

    geo_pos = o_prod * (o_pos_rate - n_pos_rate) / 100.0
    geo_net = o_prod * (o_net_rate - n_net_rate) / 100.0

    return {
        "outside_product_ventas": _round_money(o_prod),
        "neiva_product_ventas": _round_money(n_prod),
        "outside_excess_positive": _round_money(o_pos),
        "neiva_excess_positive": _round_money(n_pos),
        "outside_excess_net": _round_money(o_net),
        "neiva_excess_net": _round_money(n_net),
        "outside_positive_rate_pct": round(o_pos_rate, 4),
        "neiva_positive_rate_pct": round(n_pos_rate, 4),
        "outside_net_rate_pct": round(o_net_rate, 4),
        "neiva_net_rate_pct": round(n_net_rate, 4),
        "delta_positive_pp": _pp(o_pos_rate, n_pos_rate),
        "delta_net_pp": _pp(o_net_rate, n_net_rate),
        "placebo_adjusted_positive": _round_money(geo_pos),
        "placebo_adjusted_net": _round_money(geo_net),
        "interpretation": (
            "placebo_adjusted_positive = outside_product_ventas × "
            "(outside_positive_rate − neiva_positive_rate). "
            "This is an upper-bound geo differential of price dispersion, "
            "NOT measured freight cost or revenue."
        ),
    }


def process_rows(
    rows: list[dict[str, Any]],
    articulos: dict[str, dict[str, Any]],
    cust_tariff: dict[int, int],
    prices: dict[tuple[int, int], float],
    venta_hist_by_sku: dict[str, list[tuple[datetime, float]]],
) -> dict[str, Any]:
    zones = {
        "outside": empty_bucket(),
        "neiva": empty_bucket(),
    }
    by_year: dict[str, dict[int, dict[str, Any]]] = {
        "outside": defaultdict(empty_bucket),
        "neiva": defaultdict(empty_bucket),
    }
    by_dept: dict[str, dict[str, Any]] = defaultdict(empty_bucket)
    by_city: dict[str, dict[str, Any]] = defaultdict(empty_bucket)

    # vendor -> zone -> bucket
    vendors: dict[str, dict[str, dict[str, Any]]] = {
        code: {"outside": empty_bucket(), "neiva": empty_bucket()}
        for code in OUTSIDE_VENDORS
    }
    for code, name in OUTSIDE_VENDORS.items():
        for z in ("outside", "neiva"):
            vendors[code][z]["vendedor_nombre"] = name
            vendors[code][z]["vendedor_codigo"] = code
            vendors[code][z]["zone"] = z

    freight_sku_totals: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "nombre": "",
            "ventas": 0.0,
            "costo": 0.0,
            "utilidad": 0.0,
            "qty": 0.0,
            "lines": 0,
            "outside_ventas": 0.0,
            "neiva_ventas": 0.0,
        }
    )

    # Paired estimator: (sku, tarifas_id, year, month) -> zone -> list of unit prices + qty
    paired: dict[
        tuple[str, int, int, int], dict[str, list[tuple[float, float]]]
    ] = defaultdict(lambda: {"outside": [], "neiva": []})

    # v2.1: manager-filter sensitivity + other-vendor placebo + Felipe deep-dive
    mgr_zones = {"outside": empty_bucket(), "neiva": empty_bucket()}
    other_vendors = {
        "outside": empty_bucket(),
        "neiva": empty_bucket(),
    }
    felipe_near = empty_bucket()
    felipe_ex_pereira = empty_bucket()
    felipe_buckets = {
        "le_2pct": {"excess_positive": 0.0, "lines": 0, "product_ventas": 0.0},
        "gt2_le10pct": {"excess_positive": 0.0, "lines": 0, "product_ventas": 0.0},
        "gt10_le30pct": {"excess_positive": 0.0, "lines": 0, "product_ventas": 0.0},
        "gt30pct": {"excess_positive": 0.0, "lines": 0, "product_ventas": 0.0},
    }
    felipe_pereira: dict[str, Any] = {
        "ventas": 0.0,
        "product_ventas": 0.0,
        "freight_ventas": 0.0,
        "excess_positive": 0.0,
        "excess_net": 0.0,
        "lines": 0,
        "clientes": set(),  # set[str]
    }

    def _bump_excess(
        b: dict[str, Any], source: str, excess_unit: float, contrib: float
    ) -> None:
        if source == "customer_tariff_current":
            b["default_source_tariff"] += 1
        elif source == "articulos_venta_asof":
            b["default_source_venta_asof"] += 1
        elif source == "articulos_venta_current":
            b["default_source_venta_current"] += 1
        else:
            b["default_source_missing"] += 1
        b["excess_net"] += contrib
        if excess_unit > 0:
            b["excess_positive"] += contrib
            if contrib > 0:
                b["excess_positive_lines"] += 1
        elif excess_unit < 0:
            b["excess_negative"] += contrib
            if contrib < 0:
                b["excess_negative_lines"] += 1

    for r in rows:
        ciudad = (r.get("ciudad") or "").strip()
        city_norm = _norm_city(ciudad)
        zone = zone_of(ciudad)
        year = int(r.get("ano") or 0)
        month = int(r.get("mes") or 0)
        dept = (r.get("departamento") or "").strip().upper() or "(sin departamento)"
        city_key = city_norm or "(sin ciudad)"
        vcode = (r.get("vendedor_codigo") or "").strip()
        sku = (r.get("ArticulosCodigo") or "").strip()
        nombre = r.get("ArticulosNombre") or ""
        customer = r.get("TercerosNombres") or ""
        qty = _f(r.get("Cantidad"))
        ventas = _f(r.get("TotalSinIva"))
        costo = _f(r.get("ValorCosto"))
        util = ventas - costo
        freight = is_freight_line(sku, nombre)
        own_co = _is_own_company(customer)
        mgr_skip = own_co or _manager_excluded_product(nombre, freight)
        is_pereira = "PEREIRA" in city_norm
        is_near = city_norm in FELIPE_NEAR_NEIVA_CITIES

        targets = [zones[zone], by_year[zone][year]]
        if zone == "outside":
            targets.append(by_dept[dept])
            targets.append(by_city[city_key])
        if vcode in vendors:
            targets.append(vendors[vcode][zone])
        if vcode and vcode not in OUTSIDE_VENDORS:
            targets.append(other_vendors[zone])
        if not mgr_skip:
            targets.append(mgr_zones[zone])

        felipe_targets: list[dict[str, Any]] = []
        if vcode == "116" and zone == "outside":
            if is_near:
                felipe_targets.append(felipe_near)
            if not is_pereira:
                felipe_targets.append(felipe_ex_pereira)

        for b in targets + felipe_targets:
            b["lines"] += 1
            b["ventas"] += ventas
            b["costo"] += costo
            b["utilidad"] += util

        if vcode == "116" and zone == "outside" and is_pereira:
            felipe_pereira["lines"] += 1
            felipe_pereira["ventas"] += ventas
            felipe_pereira["clientes"].add((customer or "").strip().upper())

        if freight:
            for b in targets + felipe_targets:
                b["freight_lines"] += 1
                b["freight_ventas"] += ventas
                b["freight_costo"] += costo
                b["freight_utilidad"] += util
            if vcode == "116" and zone == "outside" and is_pereira:
                felipe_pereira["freight_ventas"] += ventas
            fs = freight_sku_totals[sku or nombre]
            fs["nombre"] = nombre
            fs["ventas"] += ventas
            fs["costo"] += costo
            fs["utilidad"] += util
            fs["qty"] += qty
            fs["lines"] += 1
            if zone == "outside":
                fs["outside_ventas"] += ventas
            else:
                fs["neiva_ventas"] += ventas
            continue

        for b in targets + felipe_targets:
            b["product_lines"] += 1
            b["product_ventas"] += ventas
            b["product_utilidad"] += util
        if vcode == "116" and zone == "outside" and is_pereira:
            felipe_pereira["product_ventas"] += ventas

        default_unit, source, tarifas_id = resolve_default_unit(
            sku,
            r.get("TercerosID"),
            r.get("Fecha"),
            articulos,
            cust_tariff,
            prices,
            venta_hist_by_sku,
        )

        if default_unit is None or qty == 0:
            for b in targets + felipe_targets:
                b["default_source_missing"] += 1
        else:
            unit_sold = ventas / qty
            excess_unit = unit_sold - default_unit
            # Bucket by whether UNIT is above/below default; qty sign lets returns reverse.
            # Matches adversarial decomposition: +cola / −cola / neto.
            contrib = excess_unit * qty
            for b in targets + felipe_targets:
                _bump_excess(b, source, excess_unit, contrib)

            if vcode == "116" and zone == "outside":
                if is_pereira:
                    felipe_pereira["excess_net"] += contrib
                    if excess_unit > 0:
                        felipe_pereira["excess_positive"] += contrib
                if excess_unit > 0 and contrib > 0:
                    bkey = _excess_bucket_key(excess_unit, default_unit)
                    if bkey in felipe_buckets:
                        felipe_buckets[bkey]["excess_positive"] += contrib
                        felipe_buckets[bkey]["lines"] += 1
                        felipe_buckets[bkey]["product_ventas"] += ventas

            # Paired cells: need a tariff id (0 = venta fallback) and both zones later
            tf_key = tarifas_id if tarifas_id is not None else 0
            if year and month and sku:
                paired[(sku, tf_key, year, month)][zone].append((unit_sold, qty))

    def _finalize_zone(zname: str) -> dict[str, Any]:
        return {
            "overall": finalize_bucket(zones[zname]),
            "by_year": {
                str(y): finalize_bucket(b) for y, b in sorted(by_year[zname].items())
            },
        }

    outside_fin = _finalize_zone("outside")
    neiva_fin = _finalize_zone("neiva")
    placebo_overall = _apply_placebo(outside_fin["overall"], neiva_fin["overall"])

    top_depts = sorted(
        ((k, finalize_bucket(v)) for k, v in by_dept.items()),
        key=lambda kv: kv[1]["ventas"],
        reverse=True,
    )[:15]
    top_cities = sorted(
        ((k, finalize_bucket(v)) for k, v in by_city.items()),
        key=lambda kv: kv[1]["ventas"],
        reverse=True,
    )[:20]

    freight_skus = sorted(
        (
            {
                "sku": sku,
                "nombre": d["nombre"],
                "ventas": _round_money(d["ventas"]),
                "costo": _round_money(d["costo"]),
                "utilidad": _round_money(d["utilidad"]),
                "margen_pct": round(_pct(d["utilidad"], d["ventas"]), 2),
                "qty": _round_money(d["qty"]),
                "lines": d["lines"],
                "outside_ventas": _round_money(d["outside_ventas"]),
                "neiva_ventas": _round_money(d["neiva_ventas"]),
            }
            for sku, d in freight_sku_totals.items()
        ),
        key=lambda x: x["ventas"],
        reverse=True,
    )

    vendor_section: dict[str, Any] = {}
    for code, name in OUTSIDE_VENDORS.items():
        o_b = finalize_bucket(vendors[code]["outside"])
        n_b = finalize_bucket(vendors[code]["neiva"])
        placebo = _apply_placebo(o_b, n_b)
        vendor_section[code] = {
            "vendedor_codigo": code,
            "vendedor_nombre": name,
            "outside": o_b,
            "neiva": n_b,
            "placebo": placebo,
        }

    # Outside-vendor block (outside zone only)
    ov_ventas = sum(v["outside"]["ventas"] for v in vendor_section.values())
    ov_util = sum(v["outside"]["utilidad"] for v in vendor_section.values())
    ov_freight = sum(v["outside"]["freight_ventas"] for v in vendor_section.values())
    ov_pos = sum(v["outside"]["excess_positive"] for v in vendor_section.values())
    ov_net = sum(v["outside"]["excess_net"] for v in vendor_section.values())
    ov_placebo_pos = sum(
        v["placebo"]["placebo_adjusted_positive"] for v in vendor_section.values()
    )
    ov_placebo_net = sum(
        v["placebo"]["placebo_adjusted_net"] for v in vendor_section.values()
    )
    o_overall = outside_fin["overall"]

    # Paired SKU × tariff × month median comparison
    paired_contrib = 0.0
    paired_cells = 0
    paired_qty = 0.0
    for _key, zones_u in paired.items():
        out_u = zones_u["outside"]
        nei_u = zones_u["neiva"]
        if len(out_u) < 2 or len(nei_u) < 2:
            continue
        med_o = statistics.median(u for u, _q in out_u)
        med_n = statistics.median(u for u, _q in nei_u)
        qty_o = sum(q for _u, q in out_u)
        if qty_o == 0:
            continue
        paired_contrib += (med_o - med_n) * qty_o
        paired_cells += 1
        paired_qty += qty_o

    paired_estimate = {
        "cells_with_both_zones_min2": paired_cells,
        "outside_qty_in_paired_cells": _round_money(paired_qty),
        "paired_median_unit_delta_x_qty": _round_money(paired_contrib),
        "note": (
            "For each (SKU, TarifasID|0, year, month) with ≥2 unit prices in both "
            "zones: (median_outside − median_neiva) × outside_qty. Independent of "
            "catalog baseline drift; still confounded by mix/negotiation."
        ),
    }

    mgr_out = finalize_bucket(mgr_zones["outside"])
    mgr_nei = finalize_bucket(mgr_zones["neiva"])
    mgr_placebo = _apply_placebo(mgr_out, mgr_nei)
    other_out = finalize_bucket(other_vendors["outside"])
    other_nei = finalize_bucket(other_vendors["neiva"])
    other_placebo = _apply_placebo(other_out, other_nei)

    felipe_full = vendor_section["116"]["outside"]
    felipe_near_f = finalize_bucket(felipe_near)
    felipe_ex_p = finalize_bucket(felipe_ex_pereira)
    bucket_rows = {
        k: {
            "excess_positive": _round_money(v["excess_positive"]),
            "lines": v["lines"],
            "product_ventas": _round_money(v["product_ventas"]),
            "share_of_felipe_excess_positive_pct": round(
                _pct(v["excess_positive"], felipe_full["excess_positive"]), 2
            ),
        }
        for k, v in felipe_buckets.items()
    }
    felipe_deep = {
        "near_neiva_cities": sorted(FELIPE_NEAR_NEIVA_CITIES),
        "near_neiva_corridor": {
            **felipe_near_f,
            "share_of_felipe_outside_ventas_pct": round(
                _pct(felipe_near_f["ventas"], felipe_full["ventas"]), 2
            ),
            "note": (
                "Palermo/Campoalegre/Rivera/Santa María/Hobo — adversarial F3 corridor; "
                "expect low explicit freight if pickup / free delivery."
            ),
        },
        "excluding_pereira": {
            **felipe_ex_p,
            "note": "Felipe outside lines with ciudad not containing PEREIRA.",
        },
        "pereira_only": {
            "lines": felipe_pereira["lines"],
            "ventas": _round_money(felipe_pereira["ventas"]),
            "product_ventas": _round_money(felipe_pereira["product_ventas"]),
            "freight_ventas": _round_money(felipe_pereira["freight_ventas"]),
            "excess_positive": _round_money(felipe_pereira["excess_positive"]),
            "excess_net": _round_money(felipe_pereira["excess_net"]),
            "distinct_customers": len(felipe_pereira["clientes"]),
            "share_of_felipe_excess_positive_pct": round(
                _pct(felipe_pereira["excess_positive"], felipe_full["excess_positive"]),
                2,
            ),
        },
        "excess_positive_buckets_vs_default": bucket_rows,
        "verdict": (
            "Low explicit freight is real. Embedded-freight narrative does not hold: "
            "placebo Δ small, near-Neiva corridor dominates volume, Pereira + >30% "
            "lines concentrate much of the positive excess."
        ),
    }

    product_margen_ex_freight = {
        "outside_product_ventas": o_overall["product_ventas"],
        "outside_product_utilidad": o_overall["product_utilidad"],
        "outside_product_margen_pct": round(
            _pct(o_overall["product_utilidad"], o_overall["product_ventas"]), 2
        ),
        "outside_all_margen_pct": o_overall["margen_pct"],
        "note": (
            "Product margin excludes explicit freight SKUs. Still includes unknown "
            "carrier opex absorbed in product cost — not economic transport P&L."
        ),
    }

    return {
        "outside": {
            **outside_fin,
            "top_departamentos": [{"departamento": k, **v} for k, v in top_depts],
            "top_ciudades": [{"ciudad": k, **v} for k, v in top_cities],
        },
        "neiva": neiva_fin,
        "placebo_overall": placebo_overall,
        "paired_sku_tariff_month": paired_estimate,
        "freight_skus": freight_skus,
        "outside_vendors": vendor_section,
        "outside_vendors_block": {
            "ventas": _round_money(ov_ventas),
            "utilidad": _round_money(ov_util),
            "freight_ventas": _round_money(ov_freight),
            "excess_positive": _round_money(ov_pos),
            "excess_net": _round_money(ov_net),
            "placebo_adjusted_positive": _round_money(ov_placebo_pos),
            "placebo_adjusted_net": _round_money(ov_placebo_net),
            "share_of_outside_ventas_pct": round(
                _pct(ov_ventas, o_overall["ventas"]), 2
            ),
            "share_of_outside_utilidad_pct": round(
                _pct(ov_util, o_overall["utilidad"]), 2
            ),
        },
        "manager_filter_sensitivity": {
            "outside": mgr_out,
            "neiva": mgr_nei,
            "placebo": mgr_placebo,
            "filters": (
                "EXCLUDED_CUSTOMERS (Depósito Trujillo*) + EXCLUDED_PRODUCT_NAMES/"
                "KEYWORDS from manager_report/helpers (cemento gris, bolsas, corte, …). "
                "Freight lines kept separate before product keywords."
            ),
        },
        "other_vendors_placebo": {
            "outside": other_out,
            "neiva": other_nei,
            "placebo": other_placebo,
            "note": (
                "Vendors NOT in {035,095,116,163}. If Δ≈0, geo differential is "
                "confounded with outside-vendor pricing style (adversarial F2)."
            ),
        },
        "felipe_deep_dive": felipe_deep,
        "product_margen_ex_freight": product_margen_ex_freight,
    }


def _source_coverage(o: dict[str, Any]) -> dict[str, float]:
    denom = max(
        o["default_source_tariff"]
        + o["default_source_venta_asof"]
        + o["default_source_venta_current"]
        + o["default_source_missing"],
        1,
    )
    return {
        "default_source_tariff_pct": round(100 * o["default_source_tariff"] / denom, 2),
        "default_source_venta_asof_pct": round(
            100 * o["default_source_venta_asof"] / denom, 2
        ),
        "default_source_venta_current_pct": round(
            100 * o["default_source_venta_current"] / denom, 2
        ),
        "default_source_missing_pct": round(
            100 * o["default_source_missing"] / denom, 2
        ),
    }


def render_markdown(payload: dict[str, Any]) -> str:
    m = payload["methodology"]
    o = payload["results"]["outside"]["overall"]
    n = payload["results"]["neiva"]["overall"]
    pl = payload["results"]["placebo_overall"]
    paired = payload["results"]["paired_sku_tariff_month"]
    ov = payload["results"]["outside_vendors"]
    block = payload["results"]["outside_vendors_block"]
    lines: list[str] = []

    lines.append("# Fuera de Neiva — utilidad y transporte (metodología v2.1)")
    lines.append("")
    lines.append(f"**Generado:** {payload['generated_at']}")
    years = ", ".join(str(y) for y in payload["years"])
    lines.append(
        f"**Periodo:** {years} (2026 = YTD; no comparar implícito YoY como tendencia de flete)"
    )
    lines.append(
        f"**Exclusiones documento:** `{', '.join(payload['excluded_document_codes'])}`"
    )
    lines.append(f"**Metodología:** `{payload['methodology_version']}`")
    lines.append("")

    lines.append("## Cambios de metodología (v2 → v2.1)")
    lines.append("")
    lines.append(
        "- **Exceso bruto + y neto:** se publican `excess_positive`, `excess_negative` y "
        "`excess_net` (ya no se llama “transporte” solo a la cola positiva truncada)."
    )
    lines.append(
        "- **Placebo Neiva:** mismo proxy de precio en clientes `ciudad LIKE '%NEIVA%'`; "
        "lo geo-atribuible es `outside_rate − neiva_rate` × ventas producto fuera."
    )
    lines.append(
        "- **Defaults:** `AdmPrecios` sigue siendo tarifa **actual** (sin as-of). "
        "Fallback `ArticulosVenta` usa `HistoriaAdmArticulos` cuando la Fecha parsea. "
        "**No** se afirman tendencias YoY de transporte implícito."
    )
    lines.append(
        "- **Pareado SKU×tarifa×mes:** mediana unitaria FUERA vs NEIVA (independiente del catálogo)."
    )
    lines.append(
        "- **Flete explícito** se reporta aparte; utilidad ≈ ventas es esperable si `ValorCosto≈0` "
        "(no es margen económico real — falta costo de transportadora)."
    )
    lines.append(
        "- Vendedores 035/095/116/163 se reevalúan con métricas corregidas; "
        "no se afirma flete embebido masivo sin Δ placebo."
    )
    lines.append(
        "- **v2.1:** deep-dive Felipe (corredor cercano, sin Pereira, buckets >30%); "
        "sensibilidad filtros manager-report; placebo de vendedores no-externos; "
        "margen producto sin flete explícito; `PreciosIncremento` declarado."
    )
    lines.append("")

    lines.append("## Definición geográfica")
    lines.append("")
    lines.append(
        "Fuera de Neiva = `UPPER(ciudad)` **no** contiene `NEIVA` (maestro del cliente en "
        "`banco_datos`, no bodega ni dirección de entrega). Huila cercano (Palermo, Rivera, etc.) "
        "cuenta como fuera y diluye el proxy de distancia."
    )
    lines.append("")

    lines.append("## Metodología — métricas")
    lines.append("")
    lines.append(
        "1. **Flete explícito:** SKU prefijo `008050` / `011001`, o nombre con "
        "`TRANSPORTE` / `FLETE`."
    )
    lines.append(
        "2. **Dispersión vs default (no = flete):** unitario = `TotalSinIva/Cantidad`; "
        "default = `AdmPrecios` actual de la tarifa del tercero (`Cantidad=0`, excl. "
        "`006 AL COSTO`), else `ArticulosVenta` as-of/current. "
        "`excess_positive` = Σ (unit−default)×qty **cuando unit>default** (qty negativo revierte); "
        "`excess_negative` = lo mismo cuando unit<default; `excess_net` = suma firmada."
    )
    lines.append(
        "3. **Placebo-ajustado:** diferencial de tasas FUERA−NEIVA × ventas producto fuera. "
        "Techo de señal geográfica de precio, no ingreso de flete."
    )
    lines.append(
        "4. **Pareado:** celdas (SKU, TarifasID|0, año, mes) con ≥2 observaciones en ambas zonas."
    )
    lines.append("")
    cov = m["default_source_coverage_outside"]
    lines.append(
        f"Cobertura default (fuera): tarifa actual {cov['default_source_tariff_pct']}% · "
        f"ArticulosVenta as-of {cov['default_source_venta_asof_pct']}% · "
        f"ArticulosVenta actual {cov['default_source_venta_current_pct']}% · "
        f"sin precio {cov['default_source_missing_pct']}%."
    )
    lines.append("")

    lines.append("## Cifra defendible hoy")
    lines.append("")
    lines.append(
        f"**Flete explícito facturado fuera de Neiva = {_cop(o['freight_ventas'])} de ingreso**, "
        f"con costo de transportadora desconocido. "
        f"Utilidad contable del SKU de flete {_cop(o['freight_utilidad'])} "
        f"(margen {o['freight_margen_pct']}%) ≈ ventas porque `ValorCosto`≈0 en "
        f"`banco_datos` — **no** es utilidad económica de transporte."
    )
    lines.append("")
    lines.append(
        f"También se facturó flete explícito a clientes Neiva: {_cop(n['freight_ventas'])} "
        f"(debilitando “flete = solo fuera”)."
    )
    lines.append("")

    lines.append("## Hallazgos — fuera de Neiva (corregido)")
    lines.append("")
    lines.append("| Métrica | Valor |")
    lines.append("|---|---:|")
    lines.append(f"| Líneas | {o['lines']:,} |".replace(",", "."))
    lines.append(f"| Ventas (sin IVA) | {_cop(o['ventas'])} |")
    lines.append(
        f"| Utilidad (producto+flete, sin costo transportadora) | {_cop(o['utilidad'])} |"
    )
    lines.append(f"| Margen bruto contable | {o['margen_pct']}% |")
    lines.append(f"| Ventas producto | {_cop(o['product_ventas'])} |")
    lines.append(f"| Flete explícito (ventas) | {_cop(o['freight_ventas'])} |")
    lines.append(
        f"| Flete explícito (utilidad contable) | {_cop(o['freight_utilidad'])} |"
    )
    lines.append(
        f"| Exceso **positivo** vs default (cola +) | {_cop(o['excess_positive'])} "
        f"({o['excess_positive_share_of_product_ventas_pct']}% prod.) |"
    )
    lines.append(f"| Exceso **negativo** vs default | {_cop(o['excess_negative'])} |")
    lines.append(
        f"| Exceso **neto** vs default | {_cop(o['excess_net'])} "
        f"({o['excess_net_share_of_product_ventas_pct']}% prod.) |"
    )
    lines.append(
        f"| Placebo-ajustado (positivo, FUERA−NEIVA) | {_cop(pl['placebo_adjusted_positive'])} "
        f"(Δ {pl['delta_positive_pp']} pp) |"
    )
    lines.append(
        f"| Placebo-ajustado (neto) | {_cop(pl['placebo_adjusted_net'])} "
        f"(Δ {pl['delta_net_pp']} pp) |"
    )
    lines.append(
        f"| Pareado mediana SKU×tarifa×mes × qty fuera | {_cop(paired['paired_median_unit_delta_x_qty'])} "
        f"({paired['cells_with_both_zones_min2']} celdas) |"
    )
    lines.append("")

    lines.append("### Placebo Neiva (mismo método)")
    lines.append("")
    lines.append(
        "| Zona | Ventas producto | Exceso + | Tasa + | Exceso neto | Tasa neta |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|")
    lines.append(
        f"| FUERA | {_cop(o['product_ventas'])} | {_cop(o['excess_positive'])} | "
        f"{pl['outside_positive_rate_pct']}% | {_cop(o['excess_net'])} | "
        f"{pl['outside_net_rate_pct']}% |"
    )
    lines.append(
        f"| NEIVA | {_cop(n['product_ventas'])} | {_cop(n['excess_positive'])} | "
        f"{pl['neiva_positive_rate_pct']}% | {_cop(n['excess_net'])} | "
        f"{pl['neiva_net_rate_pct']}% |"
    )
    lines.append("")
    lines.append(
        f"Diferencial de tasa positiva FUERA−NEIVA: "
        f"**{_cop(pl['placebo_adjusted_positive'])}** "
        f"(no {_cop(o['excess_positive'])} de cola truncada). "
        f"El neto fuera es {_cop(o['excess_net'])}: en promedio se vende "
        f"**por debajo** del default actual. "
        f"El estimador pareado SKU×tarifa×mes es "
        f"**{_cop(paired['paired_median_unit_delta_x_qty'])}** "
        f"(mediana fuera < mediana Neiva en agregado) — "
        f"no sostiene recargo geográfico sistemático. "
        f"`placebo_adjusted_net` positivo solo refleja que Neiva está "
        f"**más** por debajo del default; no es flete."
    )
    lines.append("")

    lines.append("### Por año (solo flete explícito es comparable)")
    lines.append("")
    lines.append("| Año | Zona | Ventas | Flete explícito | Exceso + | Exceso neto |")
    lines.append("|---|---|---:|---:|---:|---:|")
    for year in sorted(
        set(payload["results"]["outside"]["by_year"])
        | set(payload["results"]["neiva"]["by_year"])
    ):
        for zlabel, zkey in (("FUERA", "outside"), ("NEIVA", "neiva")):
            b = payload["results"][zkey]["by_year"].get(year)
            if not b:
                continue
            lines.append(
                f"| {year} | {zlabel} | {_cop(b['ventas'])} | "
                f"{_cop(b['freight_ventas'])} | {_cop(b['excess_positive'])} | "
                f"{_cop(b['excess_net'])} |"
            )
    lines.append("")
    lines.append(
        "> **No interpretar** la serie de exceso +/neto por año como tendencia de "
        "transporte: el default de tarifa es el catálogo **actual**, no point-in-time."
    )
    lines.append("")

    lines.append("### Top departamentos fuera (ventas)")
    lines.append("")
    lines.append("| Departamento | Ventas | Flete explícito | Exceso + | Exceso neto |")
    lines.append("|---|---:|---:|---:|---:|")
    for d in payload["results"]["outside"]["top_departamentos"][:10]:
        lines.append(
            f"| {d['departamento']} | {_cop(d['ventas'])} | "
            f"{_cop(d['freight_ventas'])} | {_cop(d['excess_positive'])} | "
            f"{_cop(d['excess_net'])} |"
        )
    lines.append("")

    lines.append("### SKUs de flete explícito (todas las zonas en el extract)")
    lines.append("")
    lines.append(
        "| SKU | Nombre | Ventas | Costo | Utilidad | Margen | Fuera | Neiva |"
    )
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    for s in payload["results"]["freight_skus"]:
        lines.append(
            f"| {s['sku']} | {s['nombre']} | {_cop(s['ventas'])} | "
            f"{_cop(s['costo'])} | {_cop(s['utilidad'])} | {s['margen_pct']}% | "
            f"{_cop(s['outside_ventas'])} | {_cop(s['neiva_ventas'])} |"
        )
    lines.append("")

    lines.append("## Sección — vendedores de fuera (corregido)")
    lines.append("")
    lines.append(
        "DANIEL (095), OSCAR IVÁN (035), FELIPE (116), BETSY (163). "
        "Placebo = tasa del mismo vendedor en clientes Neiva (si tiene volumen)."
    )
    lines.append("")
    lines.append(
        f"Bloque conjunto (fuera): ventas {_cop(block['ventas'])} "
        f"({block['share_of_outside_ventas_pct']}% del fuera-Neiva) · "
        f"flete explícito {_cop(block['freight_ventas'])} · "
        f"exceso + {_cop(block['excess_positive'])} · "
        f"exceso neto {_cop(block['excess_net'])} · "
        f"placebo-ajustado + {_cop(block['placebo_adjusted_positive'])} · "
        f"placebo-ajustado neto {_cop(block['placebo_adjusted_net'])}."
    )
    lines.append("")
    lines.append(
        "| Código | Vendedor | Ventas fuera | Flete explícito | Exceso + | "
        "Exceso neto | Tasa + fuera | Tasa + Neiva | Placebo-adj + | Placebo-adj neto |"
    )
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for code in ("035", "095", "116", "163"):
        v = ov[code]
        xo = v["outside"]
        p = v["placebo"]
        lines.append(
            f"| {code} | {v['vendedor_nombre']} | {_cop(xo['ventas'])} | "
            f"{_cop(xo['freight_ventas'])} | {_cop(xo['excess_positive'])} | "
            f"{_cop(xo['excess_net'])} | {p['outside_positive_rate_pct']}% | "
            f"{p['neiva_positive_rate_pct']}% | "
            f"{_cop(p['placebo_adjusted_positive'])} | "
            f"{_cop(p['placebo_adjusted_net'])} |"
        )
    lines.append("")

    lines.append("### Lectura por vendedor (sin sobreclaim)")
    lines.append("")
    for code in ("035", "095", "116", "163"):
        v = ov[code]
        xo = v["outside"]
        xn = v["neiva"]
        p = v["placebo"]
        lines.append(
            f"- **{code} {v['vendedor_nombre']}:** flete explícito "
            f"{_cop(xo['freight_ventas'])} ({xo['freight_share_of_ventas_pct']}% ventas); "
            f"exceso + fuera {_cop(xo['excess_positive'])} "
            f"({p['outside_positive_rate_pct']}% prod.) vs Neiva "
            f"{_cop(xn['excess_positive'])} ({p['neiva_positive_rate_pct']}%); "
            f"Δ placebo + {_cop(p['placebo_adjusted_positive'])}; "
            f"exceso neto fuera {_cop(xo['excess_net'])}; "
            f"placebo-adj neto {_cop(p['placebo_adjusted_net'])}."
        )
    lines.append("")

    felipe = ov["116"]
    fp = felipe["placebo"]
    fd = payload["results"]["felipe_deep_dive"]
    near = fd["near_neiva_corridor"]
    pereira = fd["pereira_only"]
    buckets = fd["excess_positive_buckets_vs_default"]
    lines.append("### Felipe (116) — veredicto bajo método corregido")
    lines.append("")
    lines.append(
        f"Flete explícito bajo sigue siendo cierto "
        f"({_cop(felipe['outside']['freight_ventas'])}, "
        f"{felipe['outside']['freight_share_of_ventas_pct']}% de ventas). "
        f"La narrativa de “mucho flete embebido” **no se sostiene**: "
        f"su tasa + fuera ({fp['outside_positive_rate_pct']}%) es similar a Neiva "
        f"({fp['neiva_positive_rate_pct']}%), Δ placebo + solo "
        f"{_cop(fp['placebo_adjusted_positive'])}, y el exceso neto fuera es "
        f"{_cop(felipe['outside']['excess_net'])}."
    )
    lines.append("")
    lines.append(
        f"- **Corredor cercano** ({', '.join(fd['near_neiva_cities'])}): "
        f"{_cop(near['ventas'])} ventas "
        f"({near['share_of_felipe_outside_ventas_pct']}% de su fuera) · "
        f"flete explícito {_cop(near['freight_ventas'])}."
    )
    lines.append(
        f"- **Pereira:** {_cop(pereira['ventas'])} ventas · exceso + "
        f"{_cop(pereira['excess_positive'])} "
        f"({pereira['share_of_felipe_excess_positive_pct']}% de su exceso +) · "
        f"{pereira['distinct_customers']} cliente(s)."
    )
    lines.append(
        f"- **Sin Pereira:** ventas {_cop(fd['excluding_pereira']['ventas'])} · "
        f"exceso + {_cop(fd['excluding_pereira']['excess_positive'])} · "
        f"exceso neto {_cop(fd['excluding_pereira']['excess_net'])}."
    )
    lines.append(
        f"- **Buckets exceso + vs default:** ≤2% {_cop(buckets['le_2pct']['excess_positive'])} · "
        f"2–10% {_cop(buckets['gt2_le10pct']['excess_positive'])} · "
        f"10–30% {_cop(buckets['gt10_le30pct']['excess_positive'])} · "
        f">30% {_cop(buckets['gt30pct']['excess_positive'])} "
        f"({buckets['gt30pct']['share_of_felipe_excess_positive_pct']}% del exceso +; "
        f"sospecha UoM/SKU)."
    )
    lines.append("")

    mgr = payload["results"]["manager_filter_sensitivity"]
    oth = payload["results"]["other_vendors_placebo"]
    pm = payload["results"]["product_margen_ex_freight"]
    lines.append("## Sensibilidades (v2.1)")
    lines.append("")
    lines.append(
        f"- **Filtros manager-report** (propios + cemento/bolsas/corte): "
        f"fuera ventas {_cop(mgr['outside']['ventas'])} · flete "
        f"{_cop(mgr['outside']['freight_ventas'])} · exceso neto "
        f"{_cop(mgr['outside']['excess_net'])} · placebo+ "
        f"{_cop(mgr['placebo']['placebo_adjusted_positive'])}."
    )
    lines.append(
        f"- **Vendedores no-externos** (≠ 035/095/116/163): tasa + fuera "
        f"{oth['placebo']['outside_positive_rate_pct']}% vs Neiva "
        f"{oth['placebo']['neiva_positive_rate_pct']}% · Δ placebo+ "
        f"{_cop(oth['placebo']['placebo_adjusted_positive'])} "
        f"(si ≈0, el diferencial geo vive en el estilo de los 4 externos)."
    )
    lines.append(
        f"- **Margen producto sin flete explícito:** "
        f"{pm['outside_product_margen_pct']}% "
        f"(vs margen total {pm['outside_all_margen_pct']}% que incluye flete con costo≈0)."
    )
    pi = payload["methodology"].get("precios_incremento", {})
    if pi:
        lines.append(
            f"- **PreciosIncremento:** {pi.get('rows_nonzero_cantidad0', '?')} / "
            f"{pi.get('rows_cantidad0', '?')} filas Cantidad=0 con incremento ≠ 0 "
            f"({pi.get('pct_nonzero', '?')}%). No se aplica aquí (alineado quote tool); "
            f"semántica POS no validada."
        )
    lines.append("")

    lines.append("## Caveats")
    lines.append("")
    for c in payload["caveats"]:
        lines.append(f"- {c}")
    lines.append("")
    return "\n".join(lines)


def _html_cop(n: float) -> str:
    return html_lib.escape(_cop(n))


def _html_m(n: float) -> str:
    """Millions COP for dashboard cards."""
    sign = "-" if n < 0 else ""
    val = abs(n) / 1e6
    return html_lib.escape(
        sign
        + f"${val:,.1f}".replace(",", "X").replace(".", ",").replace("X", ".")
        + " M"
    )


def render_html(payload: dict[str, Any]) -> str:
    """Self-contained Spanish HTML dashboard for sharing."""
    h = payload["headline"]
    o = payload["results"]["outside"]["overall"]
    n = payload["results"]["neiva"]["overall"]
    pl = payload["results"]["placebo_overall"]
    block = payload["results"]["outside_vendors_block"]
    ov = payload["results"]["outside_vendors"]
    depts = payload["results"]["outside"]["top_departamentos"][:6]
    fd = payload["results"]["felipe_deep_dive"]
    mgr = payload["results"]["manager_filter_sensitivity"]
    oth = payload["results"]["other_vendors_placebo"]
    pm = payload["results"]["product_margen_ex_freight"]
    paired = payload["results"]["paired_sku_tariff_month"]
    years = ", ".join(str(y) for y in payload["years"])
    gen = html_lib.escape(str(payload["generated_at"])[:19])

    vendor_rows = ""
    for code in ("035", "095", "116", "163"):
        v = ov[code]
        xo = v["outside"]
        p = v["placebo"]
        short = {
            "035": "Óscar Iván",
            "095": "Daniel",
            "116": "Felipe",
            "163": "Betsy",
        }[code]
        vendor_rows += (
            f"<tr><td>{code} {html_lib.escape(short)}</td>"
            f"<td class='n'>{_html_cop(xo['ventas'])}</td>"
            f"<td class='n'>{_html_cop(xo['freight_ventas'])}</td>"
            f"<td class='n'>{xo['freight_share_of_ventas_pct']}%</td>"
            f"<td class='n'>{_html_cop(p['placebo_adjusted_positive'])}</td>"
            f"<td class='n'>{_html_cop(xo['excess_net'])}</td></tr>\n"
        )

    dept_rows = ""
    for d in depts:
        share = (
            round(100.0 * d["freight_ventas"] / d["ventas"], 2) if d["ventas"] else 0
        )
        dept_rows += (
            f"<tr><td>{html_lib.escape(d['departamento'])}</td>"
            f"<td class='n'>{_html_cop(d['ventas'])}</td>"
            f"<td class='n'>{_html_cop(d['freight_ventas'])}</td>"
            f"<td class='n'>{share}%</td></tr>\n"
        )

    near = fd["near_neiva_corridor"]
    pereira = fd["pereira_only"]
    buckets = fd["excess_positive_buckets_vs_default"]
    caveats = "".join(f"<li>{html_lib.escape(c)}</li>" for c in payload["caveats"])
    pi = payload["methodology"].get("precios_incremento", {})

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Fuera de Neiva — flete y utilidad</title>
<style>
:root {{
  --bg: #f7f6f2; --ink: #1a1a1a; --muted: #5c5c5c; --line: #d9d6ce;
  --card: #fff; --ok: #1b6b3a; --warn: #8a5a00; --bad: #8b1e1e; --accent: #0b4f6c;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; font-family: "Segoe UI", system-ui, sans-serif; color: var(--ink);
  background: var(--bg); line-height: 1.45;
}}
main {{ max-width: 980px; margin: 0 auto; padding: 28px 20px 64px; }}
h1 {{ font-size: 1.75rem; margin: 0 0 6px; font-weight: 650; }}
h2 {{ font-size: 1.2rem; margin: 28px 0 10px; border-bottom: 1px solid var(--line); padding-bottom: 6px; }}
h3 {{ font-size: 1rem; margin: 18px 0 8px; }}
.sub {{ color: var(--muted); font-size: 0.95rem; margin-bottom: 14px; }}
.pills {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0 18px; }}
.pill {{
  font-size: 0.8rem; padding: 4px 10px; border: 1px solid var(--line);
  border-radius: 999px; background: var(--card);
}}
.pill.ok {{ border-color: var(--ok); color: var(--ok); }}
.pill.warn {{ border-color: var(--warn); color: var(--warn); }}
.callout {{
  background: var(--card); border-left: 4px solid var(--ok); padding: 12px 14px;
  margin: 12px 0 20px; border-radius: 0 8px 8px 0;
}}
.callout.warn {{ border-left-color: var(--warn); }}
.callout.bad {{ border-left-color: var(--bad); }}
.grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; }}
@media (max-width: 800px) {{ .grid {{ grid-template-columns: 1fr 1fr; }} }}
.card {{
  background: var(--card); border: 1px solid var(--line); border-radius: 10px;
  padding: 12px 14px;
}}
.card .label {{ color: var(--muted); font-size: 0.8rem; }}
.card .value {{ font-size: 1.25rem; font-weight: 650; margin-top: 4px; }}
.card.ok .value {{ color: var(--ok); }}
table {{ width: 100%; border-collapse: collapse; background: var(--card); font-size: 0.92rem; }}
th, td {{ padding: 8px 10px; border-bottom: 1px solid var(--line); text-align: left; }}
th {{ font-weight: 600; background: #efece4; }}
td.n, th.n {{ text-align: right; font-variant-numeric: tabular-nums; }}
.bars {{ display: grid; gap: 8px; margin: 10px 0 16px; }}
.bar-row {{ display: grid; grid-template-columns: 110px 1fr 90px; gap: 8px; align-items: center; }}
.bar-track {{ height: 10px; background: #e8e4da; border-radius: 6px; overflow: hidden; }}
.bar-fill {{ height: 100%; background: var(--accent); }}
.bar-fill.warn {{ background: var(--warn); }}
.muted {{ color: var(--muted); font-size: 0.88rem; }}
ul {{ padding-left: 1.2rem; }}
footer {{ margin-top: 28px; color: var(--muted); font-size: 0.82rem; }}
</style>
</head>
<body>
<main>
  <h1>Fuera de Neiva — flete y utilidad</h1>
  <p class="sub">{html_lib.escape(years)} · metodología {html_lib.escape(payload['methodology_version'])} · ciudad del cliente · excluye XY, AS, TS, YX, ISC · generado {gen}</p>
  <div class="pills">
    <span class="pill ok">Cifra defendible: flete explícito</span>
    <span class="pill warn">v1 $1,96 B descartado</span>
    <span class="pill">Costo transportadora desconocido</span>
  </div>

  <div class="callout">
    La única cifra de transporte que se sostiene hoy es el <strong>flete facturado</strong>
    (líneas TRANSPORTE/FLETE): <strong>{_html_m(h['defensible_explicit_freight_outside'])}</strong> fuera de Neiva.
    El costo real de la transportadora no está en banco_datos — la “utilidad” de esos SKU (~100%) es ingreso bruto.
  </div>

  <div class="grid">
    <div class="card ok"><div class="label">Flete explícito fuera</div><div class="value">{_html_m(h['defensible_explicit_freight_outside'])}</div></div>
    <div class="card"><div class="label">Ventas fuera</div><div class="value">{_html_cop(o['ventas'])}</div></div>
    <div class="card"><div class="label">Utilidad contable</div><div class="value">{_html_cop(o['utilidad'])}</div></div>
    <div class="card"><div class="label">Margen bruto</div><div class="value">{o['margen_pct']}%</div></div>
  </div>

  <h2>Qué medir y qué no</h2>
  <div class="grid" style="grid-template-columns: repeat(3, 1fr);">
    <div class="card ok"><div class="label">Usar — flete explícito</div><div class="value">{_html_m(h['defensible_explicit_freight_outside'])}</div>
      <p class="muted">También {_html_m(h['explicit_freight_neiva'])} a clientes Neiva.</p></div>
    <div class="card"><div class="label">Techo — placebo Neiva (+)</div><div class="value">{_html_m(h['placebo_adjusted_positive'])}</div>
      <p class="muted">Diferencial de precio vs Neiva, no ingreso de flete.</p></div>
    <div class="card"><div class="label">No es flete — exceso neto</div><div class="value">{_html_m(h['excess_net_outside'])}</div>
      <p class="muted">Cola + {_html_m(h['excess_positive_outside'])} · cola − {_html_m(h['excess_negative_outside'])}.</p></div>
  </div>
  <div class="callout warn">
    Estimador pareado SKU×tarifa×mes: <strong>{_html_m(paired['paired_median_unit_delta_x_qty'])}</strong>
    ({paired['cells_with_both_zones_min2']} celdas). No sostiene recargo geográfico sistemático.
    No usar YoY de exceso como tendencia de flete (AdmPrecios = catálogo actual).
  </div>

  <h2>Flete explícito por departamento (fuera)</h2>
  <div class="bars">
    {''.join(
      f"<div class='bar-row'><div>{html_lib.escape(d['departamento'][:12])}</div>"
      f"<div class='bar-track'><div class='bar-fill' style='width:{min(100, 100*d['freight_ventas']/max(depts[0]['freight_ventas'],1)):.1f}%'></div></div>"
      f"<div class='n muted'>{_html_m(d['freight_ventas'])}</div></div>"
      for d in depts
    )}
  </div>
  <table>
    <thead><tr><th>Departamento</th><th class="n">Ventas</th><th class="n">Flete</th><th class="n">% ventas</th></tr></thead>
    <tbody>{dept_rows}</tbody>
  </table>

  <h2>Vendedores de fuera</h2>
  <p class="muted">Juntos {_html_cop(block['ventas'])} ({block['share_of_outside_ventas_pct']}% del fuera) · flete {_html_m(block['freight_ventas'])}</p>
  <table>
    <thead><tr><th>Vendedor</th><th class="n">Ventas</th><th class="n">Flete expl.</th><th class="n">% ventas</th><th class="n">Placebo +</th><th class="n">Exceso neto</th></tr></thead>
    <tbody>{vendor_rows}</tbody>
  </table>

  <div class="callout bad">
    <h3 style="margin-top:0">Felipe (116) — “flete embebido” no se sostiene</h3>
    <p>Flete explícito bajo: {_html_m(ov['116']['outside']['freight_ventas'])}
    ({ov['116']['outside']['freight_share_of_ventas_pct']}% ventas). Placebo + solo
    {_html_m(ov['116']['placebo']['placebo_adjusted_positive'])}.</p>
    <ul>
      <li>Corredor cercano ({html_lib.escape(', '.join(fd['near_neiva_cities']))}):
        {_html_cop(near['ventas'])} ({near['share_of_felipe_outside_ventas_pct']}% de su fuera) ·
        flete {_html_m(near['freight_ventas'])}</li>
      <li>Pereira: exceso + {_html_m(pereira['excess_positive'])}
        ({pereira['share_of_felipe_excess_positive_pct']}% de su exceso +)</li>
      <li>Buckets &gt;30% sobre default: {_html_m(buckets['gt30pct']['excess_positive'])}
        ({buckets['gt30pct']['share_of_felipe_excess_positive_pct']}% del exceso +; sospecha UoM/SKU)</li>
    </ul>
  </div>

  <h2>Placebo Neiva</h2>
  <p>Tasa exceso + fuera {pl['outside_positive_rate_pct']}% vs Neiva {pl['neiva_positive_rate_pct']}%
  (Δ {pl['delta_positive_pp']} pp → {_html_m(pl['placebo_adjusted_positive'])}).</p>
  <p class="muted">Neiva también facturó flete {_html_m(n['freight_ventas'])}. Margen producto sin flete:
  {pm['outside_product_margen_pct']}% (vs total {pm['outside_all_margen_pct']}%).</p>

  <h2>Sensibilidades</h2>
  <ul>
    <li>Filtros manager-report: flete fuera {_html_m(mgr['outside']['freight_ventas'])} · placebo+ {_html_m(mgr['placebo']['placebo_adjusted_positive'])}</li>
    <li>Vendedores no-externos: tasa + {oth['placebo']['outside_positive_rate_pct']}% vs {oth['placebo']['neiva_positive_rate_pct']}% ·
      placebo+ {_html_m(oth['placebo']['placebo_adjusted_positive'])}</li>
    <li>PreciosIncremento ≠ 0 en {pi.get('pct_nonzero', '?')}% de filas Cantidad=0 — no aplicado aquí</li>
  </ul>

  <h2>Caveats</h2>
  <ul>{caveats}</ul>

  <footer>
    Fuente: reports/OUTSIDE_NEIVA_TRANSPORT_PROFIT.json ·
    script scripts/analysis/run_outside_neiva_transport_profit.py ·
    revisión adversarial reports/OUTSIDE_NEIVA_TRANSPORT_PROFIT_ADVERSARIAL_REVIEW.md
  </footer>
</main>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--years",
        nargs="+",
        type=int,
        default=list(DEFAULT_YEARS),
        help="Calendar years to include (default: 2025 2026)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "reports",
        help="Directory for JSON/MD/HTML outputs",
    )
    parser.add_argument(
        "--html-only",
        action="store_true",
        help="Rebuild HTML from existing JSON without re-querying the DB",
    )
    args = parser.parse_args()

    dotenv.load_dotenv(REPO_ROOT / ".env")
    out_dir = args.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = "OUTSIDE_NEIVA_TRANSPORT_PROFIT"
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"
    html_path = out_dir / f"{stem}.html"

    if args.html_only:
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        html_path.write_text(render_html(payload), encoding="utf-8")
        print(f"Wrote {html_path}")
        return 0

    years = tuple(sorted(args.years))
    year_sql = ",".join(str(y) for y in years)
    excl_list = excluded_document_sql_in_list()

    db = Database()
    print("Loading J3 default prices + ArticulosVenta history…")
    articulos, cust_tariff, prices, hist_meta = load_price_refs(db)
    venta_hist_by_sku: dict[str, list[tuple[datetime, float]]] = hist_meta.pop(
        "_venta_hist_by_sku"
    )
    print(
        f"  articulos={len(articulos)} cust_tariffs={len(cust_tariff)} "
        f"precio_rows={len(prices)} venta_hist_skus={hist_meta['skus_with_venta_history']}"
    )

    # PreciosIncremento prevalence (adversarial M2) — declared, not applied
    print("Checking PreciosIncremento prevalence…")
    j3 = db.get_j3system_connection()
    cur = j3.cursor(as_dict=True)
    cur.execute(
        """
        SELECT
          COUNT(*) AS rows_cantidad0,
          SUM(CASE WHEN PreciosIncremento IS NOT NULL
                    AND CAST(PreciosIncremento AS FLOAT) <> 0 THEN 1 ELSE 0 END) AS rows_nonzero
        FROM J3System.dbo.AdmPrecios
        WHERE Cantidad = 0
        """
    )
    pi_row = cur.fetchone() or {}
    j3.close()
    pi_total = int(pi_row.get("rows_cantidad0") or 0)
    pi_nz = int(pi_row.get("rows_nonzero") or 0)
    precios_incremento = {
        "rows_cantidad0": pi_total,
        "rows_nonzero_cantidad0": pi_nz,
        "pct_nonzero": round(100.0 * pi_nz / pi_total, 2) if pi_total else 0.0,
        "applied_in_this_analysis": False,
        "note": (
            "Aligned with quote tool: PreciosIncremento not applied. "
            "POS semantics not validated here."
        ),
    }
    print(f"  PreciosIncremento nonzero={pi_nz}/{pi_total}")

    # Both zones — filter NEIVA vs outside in Python for placebo
    sql = f"""
        SELECT ano, mes, Fecha,
               LTRIM(RTRIM(vendedor_codigo)) AS vendedor_codigo,
               VendedorAsignado,
               TercerosID, TercerosNombres,
               ciudad, departamento,
               ArticulosCodigo, ArticulosNombre,
               Cantidad, TotalSinIva, ValorCosto
        FROM banco_datos
        WHERE DocumentosCodigo NOT IN ({excl_list})
          AND ano IN ({year_sql})
    """
    print("Querying sales lines (outside + Neiva for placebo)…")
    with db:
        rows = db.execute_query(sql)
    print(f"  rows={len(rows)}")

    results = process_rows(rows, articulos, cust_tariff, prices, venta_hist_by_sku)
    o = results["outside"]["overall"]
    n = results["neiva"]["overall"]
    pl = results["placebo_overall"]
    cov = _source_coverage(o)

    methodology = {
        "version": METHODOLOGY_VERSION,
        "outside_neiva_definition": (
            "UPPER(LTRIM(RTRIM(ciudad))) NOT LIKE '%NEIVA%' "
            "(customer master city; delivery modality unknown)"
        ),
        "default_price_priority": [
            "AdmPrecios.PreciosValor CURRENT for tercero TarifasID (Cantidad=0, MAX if dup), "
            + "excluding TarifasID=6 AL COSTO — NO as-of history",
            "fallback ArticulosVenta as-of via HistoriaAdmArticulos.PrecioVenta_New when Fecha parses",
            "else current AdmArticulos.ArticulosVenta",
        ],
        "excess_rules": {
            "excess_positive": (
                "when unit_sold > default: sum (unit_sold - default) * qty "
                "(returns with qty<0 reverse the contribution)"
            ),
            "excess_negative": (
                "when unit_sold < default: sum (unit_sold - default) * qty"
            ),
            "excess_net": "sum of (unit_sold - default) * qty",
        },
        "placebo": (
            "geo_attributable = outside_product_ventas * "
            "(outside_rate - neiva_rate); not freight revenue"
        ),
        "explicit_freight_rule": (
            "SKU prefix 008050/011001 OR name contains TRANSPORTE/FLETE; "
            "kept separate from excess metrics; no double-count"
        ),
        "freight_utilidad_note": (
            "freight_utilidad ≈ freight_ventas expected when ValorCosto≈0; "
            "carrier cost not in banco_datos — not economic transport profit"
        ),
        "default_source_coverage_outside": cov,
        "historia_adm_articulos": {
            k: v for k, v in hist_meta.items() if not k.startswith("_")
        },
        "profit_definition": "TotalSinIva - ValorCosto (excludes carrier opex)",
        "excluded_document_codes": list(CANONICAL_EXCLUDED_DOCUMENT_CODES),
        "yoy_transport_trends": "INVALID for implied/excess metrics under current AdmPrecios baseline",
        "precios_incremento": precios_incremento,
        "v2_1_additions": [
            "felipe_deep_dive (near-Neiva corridor, exclude Pereira, excess buckets)",
            "manager_filter_sensitivity",
            "other_vendors_placebo",
            "product_margen_ex_freight",
            "HTML dashboard export",
        ],
    }

    caveats = [
        "Exceso vs default incluye markup, negociación, redondeo y errores UoM/SKU — no es flete contable.",
        "AdmPrecios no tiene fecha: defaults de tarifa son del catálogo actual. "
        + "Comparaciones YoY del exceso implícito NO son tendencias de transporte.",
        "HistoriaAdmArticulos solo cubre ArticulosVenta (fallback); la mayoría de líneas usa tarifa actual.",
        "Placebo-ajustado controla la tasa Neiva agregada (o por vendedor), no distancia real ni modalidad de entrega. "
        + "Placebo por vendedor es ruidoso si el vendedor tiene poco volumen Neiva (p.ej. 035/163).",
        "placebo_adjusted_net > 0 puede deberse a que Neiva descuenta más vs default — no interpretar como flete embebido.",
        "Geografía = ciudad del maestro; Huila cercano diluye “fuera” como proxy de flete.",
        "Costo real de transportadoras no está en banco_datos; utilidad de flete explícito ≈ ingreso bruto.",
        "Sensibilidad manager-report (cemento/bolsas/corte/propios) se reporta en results.manager_filter_sensitivity; "
        + "el bloque principal sigue sin excluirlos.",
        "PreciosIncremento no se aplica (alineado con quote tool); semántica POS no validada aquí — "
        + "prevalencia en methodology.precios_incremento.",
        "Muestreo operativo de despachos (InvHistoricoEntregas) y costo contable de transportadoras "
        + "siguen pendientes — no hay P&L económico de flete.",
    ]

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "methodology_version": METHODOLOGY_VERSION,
        "years": list(years),
        "excluded_document_codes": list(CANONICAL_EXCLUDED_DOCUMENT_CODES),
        "outside_vendors": OUTSIDE_VENDORS,
        "methodology": methodology,
        "caveats": caveats,
        "results": results,
        "headline": {
            "defensible_explicit_freight_outside": _round_money(o["freight_ventas"]),
            "explicit_freight_neiva": _round_money(n["freight_ventas"]),
            "excess_positive_outside": _round_money(o["excess_positive"]),
            "excess_negative_outside": _round_money(o["excess_negative"]),
            "excess_net_outside": _round_money(o["excess_net"]),
            "placebo_adjusted_positive": pl["placebo_adjusted_positive"],
            "placebo_adjusted_net": pl["placebo_adjusted_net"],
            "paired_median_delta_x_qty": results["paired_sku_tariff_month"][
                "paired_median_unit_delta_x_qty"
            ],
            "v1_total_attributed_transport_superseded": True,
            "note": (
                "Do not use v1 $1.96B total attributed transport. "
                "Defensible figure is explicit freight revenue only; "
                "placebo-adjusted positive is an upper-bound geo price differential."
            ),
        },
    }

    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    md_path.write_text(render_markdown(payload), encoding="utf-8")
    html_path.write_text(render_html(payload), encoding="utf-8")
    print(f"Wrote {json_path}")
    print(f"Wrote {md_path}")
    print(f"Wrote {html_path}")
    print(
        "Outside: ventas={:,.0f} freight={:,.0f} excess+={:,.0f} excess_net={:,.0f} "
        "placebo+={:,.0f}".format(
            o["ventas"],
            o["freight_ventas"],
            o["excess_positive"],
            o["excess_net"],
            pl["placebo_adjusted_positive"],
        )
    )
    print(
        "Neiva placebo: excess+={:,.0f} rate+={:.2f}% | Felipe placebo+={:,.0f}".format(
            n["excess_positive"],
            pl["neiva_positive_rate_pct"],
            results["outside_vendors"]["116"]["placebo"]["placebo_adjusted_positive"],
        )
    )
    fd = results["felipe_deep_dive"]
    print(
        "Felipe near={:,.0f} ({:.1f}%) pereira_excess+={:,.0f} gt30%={:,.0f}".format(
            fd["near_neiva_corridor"]["ventas"],
            fd["near_neiva_corridor"]["share_of_felipe_outside_ventas_pct"],
            fd["pereira_only"]["excess_positive"],
            fd["excess_positive_buckets_vs_default"]["gt30pct"]["excess_positive"],
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
