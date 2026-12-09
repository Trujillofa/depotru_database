"""Unit and smoke tests for freight & profitability analysis."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from business_analyzer.core import freight_analysis_cli
from business_analyzer.reports.freight_analysis import (
    FreightInputSpec,
    compute_bulky_unit_volumetric_kg,
    compute_pipe_volumetric_kg,
    compute_sku_basket_billable_kg,
    compute_tank_volumetric_kg,
    export_xlsx,
    parse_cargue_workbook,
    parse_tank_liters,
    render_html,
    render_markdown,
    resolve_destination_tariff,
    run_freight_analysis,
)
from business_analyzer.reports.freight_config import (
    VolumetricConfig,
    get_default_config,
    load_freight_config,
)


def test_parse_tank_liters_matches_tanks_and_excludes_non_tanks():
    vcfg = VolumetricConfig()

    assert parse_tank_liters("TANQUE POLINTER 5000 LTS", vcfg) == 5000.0
    assert parse_tank_liters("TANQUE POLINTER BAJITO 500LT", vcfg) == 500.0
    assert parse_tank_liters("COMEDERO POLINTER S/T 75 LTS", vcfg) == 75.0
    assert parse_tank_liters("BEBEDERO PLASTICO 250 LTR", vcfg) == 250.0

    # Wheelbarrows, float valves, and lids mention liters or capacities without being tanks
    assert parse_tank_liters("CARRETILLA 3000 (75 LTS) ANTIPINCHAZO", vcfg) is None
    assert parse_tank_liters("KIT VALVULA FLOTADOR BEBEDERO", vcfg) is None
    assert parse_tank_liters("TAPA TANQUE 1000 LT", vcfg) is None
    assert parse_tank_liters("CEMENTO GRIS CEMEX 50KG", vcfg) is None


def test_compute_tank_volumetric_kg_loose_nested_and_max_stack():
    vcfg = VolumetricConfig()
    # Loose 1.000 L tank: 1000 * (2.3 * 400 / 1000) = 920 kg
    assert compute_tank_volumetric_kg(1000.0, 1, vcfg) == pytest.approx(920.0)
    assert compute_tank_volumetric_kg(500.0, 1, vcfg) == pytest.approx(460.0)

    # Stacked 3 tanks of 1.000 L: 920 * (1 + 2 * 0.21) = 1306.4 kg
    assert compute_tank_volumetric_kg(1000.0, 3, vcfg) == pytest.approx(1306.4)

    # 12 tanks exceed max_stack=10 -> 1 stack of 10 + 1 stack of 2
    expected_12 = 920.0 * (1.0 + 9 * 0.21) + 920.0 * (1.0 + 1 * 0.21)
    assert compute_tank_volumetric_kg(1000.0, 12, vcfg) == pytest.approx(expected_12)


def test_volumetric_bulky_units_and_large_pipes():
    vcfg = VolumetricConfig()

    sanitario_kg, label = compute_bulky_unit_volumetric_kg(
        "SANITARIO ANDINO BLANCO SENCO", 2, vcfg
    )
    assert sanitario_kg == pytest.approx(196.8)
    assert "Sanitario" in label

    # Sanitary pipe is excluded from the 98.4 kg toilet rule
    tubo_san_kg, _ = compute_bulky_unit_volumetric_kg(
        'TUBO SANITARIO 4" X 6 MTS', 2, vcfg
    )
    assert tubo_san_kg == 0.0

    # Wheelbarrow gets 56 kg/u without being treated as a 75 L tank
    carr_kg, _ = compute_bulky_unit_volumetric_kg(
        "CARRETILLA 3000 (75 LTS) ANTIPINCHAZO", 3, vcfg
    )
    assert carr_kg == pytest.approx(168.0)

    cielo_kg, _ = compute_bulky_unit_volumetric_kg("CIELO RASO PVC BLANCO", 10, vcfg)
    assert cielo_kg == pytest.approx(64.3)

    # 500 mm (0.5 m) x 6 m x 400 kg/m3 = 600 kg/pipe
    pipe_kg = compute_pipe_volumetric_kg('TUBO NOVAFORT S8 500 MM-20"', 2, vcfg)
    assert pipe_kg == pytest.approx(1200.0)

    # Opt-out disables hollow-pipe volumetric charge
    vcfg_no_pipe = VolumetricConfig(pipe_volumetric_enabled=False)
    assert (
        compute_pipe_volumetric_kg('TUBO NOVAFORT S8 500 MM-20"', 2, vcfg_no_pipe)
        == 0.0
    )


def test_compute_sku_basket_billable_kg_takes_max_over_physical():
    vcfg = VolumetricConfig()

    # Physical cement 500 kg beats volumetric 0
    kg_cemento, method_cemento = compute_sku_basket_billable_kg(
        "CEMENTO GRIS CEMEX 50KG", 10, 500.0, vcfg
    )
    assert kg_cemento == pytest.approx(500.0)
    assert "bascula" in method_cemento.lower()

    # Volumetric 500 L tank (460 kg) beats physical 11 kg
    kg_tq, method_tq = compute_sku_basket_billable_kg(
        "TANQUE POLINTER BAJITO 500LT", 1, 11.0, vcfg
    )
    assert kg_tq == pytest.approx(460.0)
    assert "suelto" in method_tq


def test_resolve_destination_tariff_and_conservative_fallback():
    cfg = get_default_config()

    florencia, status, _ = resolve_destination_tariff("FLORENCIA CAQ", "CAQUETA", cfg)
    assert florencia.recommended_cop_per_ton == 115000.0
    assert florencia.minimum_cop == 45000.0
    assert florencia.is_in_official_table is True
    assert status == "tarifa_oficial"

    suaza, status_suaza, _ = resolve_destination_tariff("SUAZA", "", cfg)
    assert suaza.key == "RESTO_HUILA"
    assert suaza.recommended_cop_per_ton == 85000.0
    assert status_suaza == "tarifa_oficial"

    san_vicente, _, _ = resolve_destination_tariff("SAN VICENTE DEL CAGUÁN", "", cfg)
    assert san_vicente.recommended_cop_per_ton == 160000.0
    assert san_vicente.minimum_cop == 70000.0

    # Neiva inside a Caqueta cargue triggers explicit tax-address warning
    neiva, status_neiva, _ = resolve_destination_tariff(
        "NEIVA", "HUILA", cfg, is_caqueta_cargue_context=True
    )
    assert neiva.recommended_cop_per_ton == 45000.0
    assert status_neiva == "ciudad_fiscal_neiva_en_cargue"

    # Unmapped destination uses conservative Florencia floor and flags itself
    chaira, status_chaira, note_chaira = resolve_destination_tariff(
        "CARTAGENA DEL CHAIRÁ", "CAQUETA", cfg
    )
    assert chaira.is_in_official_table is False
    assert chaira.recommended_cop_per_ton == 115000.0
    assert status_chaira == "sin_tarifa_piso_conservador"
    assert "piso conservador" in note_chaira


def test_load_freight_config_supports_json_and_yaml(tmp_path: Path):
    json_cfg = tmp_path / "override.json"
    json_cfg.write_text(
        json.dumps(
            {
                "volumetric": {"pipe_volumetric_enabled": False, "tank_max_stack": 6},
                "benchmark": {"sales_benchmark_pct": 0.05},
            }
        ),
        encoding="utf-8",
    )
    loaded_json = load_freight_config(json_cfg)
    assert loaded_json.volumetric.pipe_volumetric_enabled is False
    assert loaded_json.volumetric.tank_max_stack == 6
    assert loaded_json.benchmark.sales_benchmark_pct == pytest.approx(0.05)

    yaml_cfg = tmp_path / "override.yaml"
    yaml_cfg.write_text(
        "volumetric:\n  long_item_min_fee_cop: 110000\n",
        encoding="utf-8",
    )
    loaded_yaml = load_freight_config(yaml_cfg)
    assert loaded_yaml.volumetric.long_item_min_fee_cop == pytest.approx(110000.0)


def _create_block_cargue_xlsx(path: Path) -> None:
    """Write a minimal two-cargue Depotru block workbook with a split invoice & TS."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Hoja1"
    ws["C1"] = "VIAJES PRUEBA CAQUETA"
    ws["C2"] = "MES: NOVIEMBRE"

    # Block 1: C01 on 2026-11-04 THS 524, includes split invoice 475001 (600 kg) + TS 11404
    ws["C4"] = "FECHA DEL CARGUE"
    ws["D4"] = "FACTURA"
    ws["E4"] = "TONELADAS"
    ws["F4"] = "VEHICULO"
    ws["C5"] = "2026-11-04"
    ws["D5"] = 475001
    ws["E5"] = 600
    ws["F5"] = "THS 524"
    ws["C6"] = "2026-11-04"
    ws["D6"] = 11404
    ws["E6"] = 500
    ws["F6"] = "THS 524"
    ws["G6"] = "SIKA CENTER"
    ws["E7"] = 1100  # block subtotal row

    # Block 2: C02 on 2026-11-06 THQ 643, carries remainder of 475001 (400 kg) + J3-only 475002 + long item 475003
    ws["C9"] = "FECHA DEL CARGUE"
    ws["D9"] = "FACTURA"
    ws["E9"] = "TONELADAS"
    ws["F9"] = "VEHICULO"
    ws["C10"] = "2026-11-06"
    ws["D10"] = 475001
    ws["E10"] = 400
    ws["F10"] = "THQ 643"
    ws["C11"] = "2026-11-06"
    ws["D11"] = 475002
    ws["E11"] = 150
    ws["F11"] = "THQ 643"
    ws["C12"] = "2026-11-06"
    ws["D12"] = 475003
    ws["E12"] = 60
    ws["F12"] = "THQ 643"
    ws["E13"] = 610

    wb.save(path)
    wb.close()


class _FakeFreightDB:
    """In-memory fake DB matching SmartBusiness or J3System read-only SQL shapes."""

    def __init__(
        self,
        *,
        sb_rows: list[dict[str, Any]] | None = None,
        j3_headers: list[dict[str, Any]] | None = None,
        j3_details: list[dict[str, Any]] | None = None,
        art_weights: dict[int, float] | None = None,
    ) -> None:
        self.sb_rows = sb_rows or []
        self.j3_headers = j3_headers or []
        self.j3_details = j3_details or []
        self.art_weights = art_weights or {}
        self.executed_queries: list[tuple[str, tuple[Any, ...]]] = []

    def execute_query(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> list[dict[str, Any]]:
        self.executed_queries.append((sql, params))
        upper = sql.upper()
        if "FROM BANCO_DATOS" in upper:
            # Handle both NumeroDocumento IN (...) and same-day basket expansion
            if "NUMERODOCUMENTO IN" in upper:
                doc_set = {int(p) for p in params if isinstance(p, int)}
                return [
                    dict(r)
                    for r in self.sb_rows
                    if int(r["NumeroDocumento"]) in doc_set
                ]
            if "TERCEROSIDENTIFICACION IN" in upper:
                dt = str(params[0])
                return [
                    dict(r)
                    for r in self.sb_rows
                    if str(r["fecha"]) == dt
                    and str(r["TercerosIdentificacion"]) in {str(x) for x in params[2:]}
                ]
            return [dict(r) for r in self.sb_rows]

        if "JOIN INVVENTASDETALLE" in upper:
            doc_set = {int(p) for p in params if isinstance(p, int)}
            return [
                dict(r) for r in self.j3_details if int(r["NumeroDocumento"]) in doc_set
            ]

        if "FROM INVVENTAS " in upper:
            doc_set = {int(p) for p in params if isinstance(p, int)}
            return [
                dict(r) for r in self.j3_headers if int(r["NumeroDocumento"]) in doc_set
            ]

        if "FROM ADMARTICULOS" in upper:
            ids = [int(p) for p in params if isinstance(p, int)]
            return [
                {"ArticulosID": aid, "ArticulosPeso": self.art_weights.get(aid, 0.0)}
                for aid in ids
            ]
        return []


def _build_fixture_dbs() -> tuple[_FakeFreightDB, _FakeFreightDB]:
    # 475001: Florencia customer, 20 x 50kg cement (1000kg) + freight line $50k
    # 475002: J3-ONLY lag invoice (missing from SB!), 3 x 500L tank ($100k unit price * 3 = $300k, $70k unit cost * 3 = $210k), Puerto Rico, $0 freight
    # 475003: Long-item invoice in Florencia (1 x PERFIL ENTREPISO X 6 MTS, 60kg -> triggers $95k minimum!)
    # 475999: Same-day sister invoice for 475001's customer, NOT in Excel
    # 11404: Canonical TS internal transfer -> excluded from sales, tracked in physical kg (500 kg)
    sb_rows = [
        {
            "DocumentosCodigo": "FED",
            "NumeroDocumento": 475001,
            "fecha": "2026-11-04",
            "TercerosIdentificacion": "1001",
            "TercerosNombres": "FERRETERIA FLORENCIA",
            "departamento": "CAQUETA",
            "ciudad": "FLORENCIA CAQ",
            "vendedor_codigo": "095",
            "VendedorAsignado": "DANIEL CAICEDO",
            "ArticulosID": 10,
            "ArticulosCodigo": "0020090002",
            "ArticulosNombre": "CEMENTO GRIS CEMEX 50KG",
            "categoria": "CEMENTO",
            "subcategoria": "GRIS",
            "Cantidad": 20,
            "TotalSinIva": 600000.0,
            "ValorCosto": 510000.0,
        },
        {
            "DocumentosCodigo": "FED",
            "NumeroDocumento": 475001,
            "fecha": "2026-11-04",
            "TercerosIdentificacion": "1001",
            "TercerosNombres": "FERRETERIA FLORENCIA",
            "departamento": "CAQUETA",
            "ciudad": "FLORENCIA CAQ",
            "vendedor_codigo": "095",
            "VendedorAsignado": "DANIEL CAICEDO",
            "ArticulosID": 99,
            "ArticulosCodigo": "0080500001",
            "ArticulosNombre": "SERVICIO DE TRANSPORTE",
            "categoria": "SERVICIOS",
            "subcategoria": "FLETE",
            "Cantidad": 1,
            "TotalSinIva": 50000.0,
            "ValorCosto": 0.0,
        },
        {
            "DocumentosCodigo": "FED",
            "NumeroDocumento": 475003,
            "fecha": "2026-11-06",
            "TercerosIdentificacion": "1003",
            "TercerosNombres": "OBRA LARGA S.A.S",
            "departamento": "CAQUETA",
            "ciudad": "FLORENCIA CAQ",
            "vendedor_codigo": "167",
            "VendedorAsignado": "OTRO VENDEDOR",
            "ArticulosID": 30,
            "ArticulosCodigo": "0050010010",
            "ArticulosNombre": "PERFIL ENTREPISO 6 MTS",
            "categoria": "ACERO",
            "subcategoria": "PERFIL",
            "Cantidad": 1,
            "TotalSinIva": 250000.0,
            "ValorCosto": 200000.0,
        },
        {
            "DocumentosCodigo": "FED",
            "NumeroDocumento": 475999,
            "fecha": "2026-11-04",
            "TercerosIdentificacion": "1001",
            "TercerosNombres": "FERRETERIA FLORENCIA",
            "departamento": "CAQUETA",
            "ciudad": "FLORENCIA CAQ",
            "vendedor_codigo": "095",
            "VendedorAsignado": "DANIEL CAICEDO",
            "ArticulosID": 40,
            "ArticulosCodigo": "0020220010",
            "ArticulosNombre": "SOLDADURA PAVCO PVC 225 GR",
            "categoria": "PEGANTES",
            "subcategoria": "PVC",
            "Cantidad": 2,
            "TotalSinIva": 100000.0,
            "ValorCosto": 70000.0,
        },
    ]

    j3_headers = [
        {
            "DocumentosCodigo": "FED",
            "NumeroDocumento": 475001,
            "fecha": "2026-11-04",
            "TercerosIdentificacion": "1001",
            "TercerosNombres": "FERRETERIA FLORENCIA",
            "ciudad": "FLORENCIA CAQ",
            "vendedor_codigo": "095",
            "vendedor_nombre": "DANIEL CAICEDO",
            "j3_net_subtotal": 650000.0,
            "j3_valor_flete": 50000.0,
        },
        {
            "DocumentosCodigo": "FED",
            "NumeroDocumento": 475002,
            "fecha": "2026-11-06",
            "TercerosIdentificacion": "1002",
            "TercerosNombres": "TANQUES DEL CAGUAN",
            "ciudad": "PUERTO RICO.",
            "vendedor_codigo": "095",
            "vendedor_nombre": "DANIEL CAICEDO",
            "j3_net_subtotal": 300000.0,
            "j3_valor_flete": 0.0,
        },
        {
            "DocumentosCodigo": "FED",
            "NumeroDocumento": 475003,
            "fecha": "2026-11-06",
            "TercerosIdentificacion": "1003",
            "TercerosNombres": "OBRA LARGA S.A.S",
            "ciudad": "FLORENCIA CAQ",
            "vendedor_codigo": "167",
            "vendedor_nombre": "OTRO VENDEDOR",
            "j3_net_subtotal": 250000.0,
            "j3_valor_flete": 0.0,
        },
        {
            "DocumentosCodigo": "TS",
            "NumeroDocumento": 11404,
            "fecha": "2026-11-04",
            "TercerosIdentificacion": "891100",
            "TercerosNombres": "DEPOSITO TRUJILLO SAS",
            "ciudad": "NEIVA",
            "vendedor_codigo": "",
            "vendedor_nombre": "",
            "j3_net_subtotal": None,
            "j3_valor_flete": 0.0,
        },
    ]

    j3_details = [
        {
            "DocumentosCodigo": "FED",
            "NumeroDocumento": 475002,
            "fecha": "2026-11-06",
            "TercerosIdentificacion": "1002",
            "TercerosNombres": "TANQUES DEL CAGUAN",
            "ciudad": "PUERTO RICO.",
            "vendedor_codigo": "095",
            "vendedor_nombre": "DANIEL CAICEDO",
            "ArticulosID": 20,
            "ArticulosCodigo": "0020340015",
            "ArticulosNombre": "TANQUE POLINTER BAJITO 500LT",
            "ArticulosPeso": 11.0,
            "Cantidad": 3,
            # J3 detail stores UNIT values -> engine must multiply by Cantidad=3!
            "unit_venta_sin_iva": 100000.0,
            "unit_valor_costo": 70000.0,
        },
        {
            "DocumentosCodigo": "TS",
            "NumeroDocumento": 11404,
            "fecha": "2026-11-04",
            "TercerosIdentificacion": "891100",
            "TercerosNombres": "DEPOSITO TRUJILLO SAS",
            "ciudad": "NEIVA",
            "vendedor_codigo": "",
            "vendedor_nombre": "",
            "ArticulosID": 10,
            "ArticulosCodigo": "0020090002",
            "ArticulosNombre": "CEMENTO GRIS CEMEX 50KG",
            "ArticulosPeso": 50.0,
            "Cantidad": 10,
            "unit_venta_sin_iva": 0.0,
            "unit_valor_costo": 0.0,
        },
    ]

    art_weights = {10: 50.0, 20: 11.0, 30: 60.0, 40: 0.25, 99: 0.0}
    return (
        _FakeFreightDB(sb_rows=sb_rows),
        _FakeFreightDB(
            j3_headers=j3_headers, j3_details=j3_details, art_weights=art_weights
        ),
    )


def test_run_freight_analysis_j3_lag_ts_exclusion_split_dedup_and_tariffs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    xlsx_path = tmp_path / "cargue_test.xlsx"
    _create_block_cargue_xlsx(xlsx_path)

    sb_db, j3_db = _build_fixture_dbs()

    def _fake_get_database(name: str | None = None):
        return j3_db if name == "J3System" else sb_db

    monkeypatch.setattr(
        "business_analyzer.reports.freight_analysis.get_database", _fake_get_database
    )

    wb = parse_cargue_workbook(xlsx_path)
    assert wb.layout == "bloques_cargue"
    assert len(wb.cargues) == 2
    assert 475001 in wb.repeated_docs

    report = run_freight_analysis(
        FreightInputSpec(xlsx_path=str(xlsx_path), title="Test Cargue")
    )
    summary = report["summary"]

    # Coverage: 475001 + 475003 from SB, 475002 from J3 lag, 11404 excluded TS
    assert summary["commercial_docs"] == 3
    assert summary["j3_only_lag_docs_count"] == 1
    assert summary["excluded_docs_count"] == 1
    assert summary["excluded_physical_kg"] == pytest.approx(500.0)
    assert summary["missing_docs_count"] == 0
    assert summary["extra_sister_docs_found"] == [475999]
    assert summary["extra_sister_with_freight"] == []

    # Ventas: 650k (475001) + 300k (475002 via 3 * 100k unit) + 250k (475003) = 1.200.000
    assert summary["ventas_netas"] == pytest.approx(1200000.0)
    assert summary["flete_cobrado"] == pytest.approx(50000.0)
    # Utilidad before transport = 1.200.000 - (510.000 + 210.000 + 200.000) = 280.000
    assert summary["utilidad_antes"] == pytest.approx(280000.0)

    # Physical kg: 1000 (cement) + 33 (3 tanks) + 60 (perfil) = 1093 kg
    assert summary["physical_kg"] == pytest.approx(1093.0)
    # 3 x 500 L nested tanks = 460 * (1 + 2 * 0.21) = 653.2 kg -> total billable = 1000 + 653.2 + 60 = 1713.2 kg
    assert summary["billable_kg"] == pytest.approx(1713.2)

    # Recommended tariffs:
    # - 475001 (Florencia, 1.0 t): $115.000 (above $45k min)
    # - 475002 (Puerto Rico, 0.6532 t * $145k/t = $94.714 > $60k min)
    # - 475003 (Florencia, 0.06 t, long item): $95.000 floor!
    expected_rec = 115000.0 + (0.6532 * 145000.0) + 95000.0
    assert summary["recommended_tariff_total"] == pytest.approx(expected_rec)
    assert summary["gap_billed_vs_recommended"] == pytest.approx(50000.0 - expected_rec)

    # Split-invoice deduplication: sum of cargue ventas MUST match portfolio unique ventas
    cargue_sum_ventas = sum(c["ventas"] for c in report["by_cargue"])
    assert cargue_sum_ventas == pytest.approx(summary["ventas_netas"])

    # Read-only guard: only SELECT queries executed
    for db in (sb_db, j3_db):
        for sql_text, _ in db.executed_queries:
            assert sql_text.lstrip().upper().startswith("SELECT")


def test_run_freight_analysis_expand_same_day_baskets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    xlsx_path = tmp_path / "cargue_test.xlsx"
    _create_block_cargue_xlsx(xlsx_path)
    sb_db, j3_db = _build_fixture_dbs()

    monkeypatch.setattr(
        "business_analyzer.reports.freight_analysis.get_database",
        lambda name=None: j3_db if name == "J3System" else sb_db,
    )

    expanded = run_freight_analysis(
        FreightInputSpec(
            xlsx_path=str(xlsx_path),
            expand_same_day_baskets=True,
        )
    )
    # Now includes 475999 (+$100.000 sales, +0.5 kg)
    assert expanded["summary"]["commercial_docs"] == 4
    assert expanded["summary"]["ventas_netas"] == pytest.approx(1300000.0)


def test_renderers_and_cli_smoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    xlsx_path = tmp_path / "cargue_test.xlsx"
    _create_block_cargue_xlsx(xlsx_path)
    sb_db, j3_db = _build_fixture_dbs()

    monkeypatch.setattr(
        "business_analyzer.reports.freight_analysis.get_database",
        lambda name=None: j3_db if name == "J3System" else sb_db,
    )

    report = run_freight_analysis(FreightInputSpec(xlsx_path=str(xlsx_path)))

    md = render_markdown(report)
    assert "## 1. Resumen ejecutivo" in md
    assert "## 5. Flete cobrado vs tarifa recomendada por destino" in md
    assert "$1.200.000" in md

    html = render_html(report)
    assert html.startswith("<!DOCTYPE html>")
    assert "&lt;strong&gt;" not in html
    assert "<strong>" in html

    out_xlsx = tmp_path / "report.xlsx"
    export_xlsx(report, out_xlsx)
    wb_out = openpyxl.load_workbook(out_xlsx, read_only=True)
    assert set(
        ["Resumen", "Por_Cargue", "Por_Destino", "Por_Cliente", "Volumetricos_y_Riesgo"]
    ).issubset(set(wb_out.sheetnames))
    wb_out.close()

    # CLI smoke: --dump-default-config
    assert freight_analysis_cli.main(["--dump-default-config"]) == 0
    dump_out = json.loads(capsys.readouterr().out)
    assert dump_out["benchmark"]["sales_benchmark_pct"] == pytest.approx(0.04)

    # CLI smoke: --dry-run on Excel
    assert (
        freight_analysis_cli.main(["--xlsx-cargue", str(xlsx_path), "--dry-run"]) == 0
    )
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["mode"] == "dry_run"
    assert dry_out["workbook_summary"]["cargues_count"] == 2

    # CLI smoke: --json with explicit invoice list (uses FakeDB)
    assert freight_analysis_cli.main(["--invoices", "475001,475002", "--json"]) == 0
    json_out = json.loads(capsys.readouterr().out)
    assert json_out["summary"]["commercial_docs"] == 2
