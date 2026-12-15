"""Tests for the real transport cost report (Contabilidad + Nómina)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from business_analyzer.core import transport_cost_cli
from business_analyzer.reports.transport_cost_report import (
    TransportCostConfig,
    export_xlsx,
    load_freight_cargues,
    render_html,
    render_markdown,
    run_transport_cost_report,
)

HEADERS = [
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
]


def _create_freight_xlsx(
    path: Path, rows: list[list[Any]], *, include_days: bool = False
) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Por_Cargue"
    headers = list(HEADERS)
    if include_days:
        headers.append("Dias")
    ws.append(headers)
    for row in rows:
        ws.append(row)
    wb.save(path)
    wb.close()


def _cargue_row(
    label: str,
    fecha: str,
    vehiculo: str,
    billable_kg: float,
    ventas: float,
    utilidad: float,
    flete: float,
    costo_probable: float,
    *,
    dias: float | None = None,
) -> list[Any]:
    row: list[Any] = [
        label,
        fecha,
        vehiculo,
        0,
        0,
        billable_kg - 100,
        billable_kg,
        ventas,
        utilidad,
        utilidad / ventas * 100.0,
        flete,
        0,
        0,
        costo_probable,
        0,
        0,
        0,
    ]
    if dias is not None:
        row.append(dias)
    return row


class _FakeTransportDB:
    """Fake J3System reader for the exact query shapes used by the report."""

    def __init__(self) -> None:
        self.queries: list[tuple[str, tuple[Any, ...]]] = []
        self.centers = [
            {"center_id": 22, "center_name": "THS 524 FOTON TURBO"},
            {"center_id": 11, "center_name": "IBK 845 CAMION BLANCO CHEVROLET"},
        ]
        self.payroll_centers = [
            {
                "center_id": 22,
                "drivers": 1,
                "sueldo": 2_000_000.0,
                "horas_extras": 500_000.0,
                "auxilio": 200_000.0,
                "core": 2_700_000.0,
                "nomina_total": 4_000_000.0,
            },
            {
                "center_id": 11,
                "drivers": 2,
                "sueldo": 4_000_000.0,
                "horas_extras": 600_000.0,
                "auxilio": 400_000.0,
                "core": 5_000_000.0,
                "nomina_total": 7_500_000.0,
            },
        ]
        self.employees = [
            {
                "center_id": 22,
                "employee_id": 101,
                "employee_name": "CONDUCTOR UNO",
                "sueldo": 2_000_000.0,
                "horas_extras": 500_000.0,
                "auxilio": 200_000.0,
                "core": 2_700_000.0,
                "devengado_total": 3_500_000.0,
            },
            {
                "center_id": 11,
                "employee_id": 201,
                "employee_name": "CONDUCTOR DOS",
                "sueldo": 2_000_000.0,
                "horas_extras": 400_000.0,
                "auxilio": 200_000.0,
                "core": 2_600_000.0,
                "devengado_total": 3_400_000.0,
            },
            {
                "center_id": 11,
                "employee_id": 202,
                "employee_name": "CONDUCTOR TRES",
                "sueldo": 2_000_000.0,
                "horas_extras": 200_000.0,
                "auxilio": 200_000.0,
                "core": 2_400_000.0,
                "devengado_total": 3_100_000.0,
            },
        ]
        self.vehicle_by_start: dict[str, list[dict[str, Any]]] = {
            "2026-11-01": [
                {"center_id": 22, "category": "combustible", "net_cop": 1_000_000},
                {"center_id": 22, "category": "peajes", "net_cop": 200_000},
                {"center_id": 22, "category": "mantenimiento", "net_cop": 500_000},
                {
                    "center_id": 22,
                    "category": "viajes_comidas_parqueo",
                    "net_cop": 100_000,
                },
                {"center_id": 11, "category": "combustible", "net_cop": 2_000_000},
                {"center_id": 11, "category": "peajes", "net_cop": 300_000},
                {"center_id": 11, "category": "mantenimiento", "net_cop": 3_000_000},
            ],
            "2025-12-01": [
                {"center_id": 22, "category": "combustible", "net_cop": 8_000_000},
                {"center_id": 22, "category": "mantenimiento", "net_cop": 4_000_000},
                {"center_id": 11, "category": "combustible", "net_cop": 24_000_000},
                {"center_id": 11, "category": "mantenimiento", "net_cop": 12_000_000},
            ],
        }

    def execute_query(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> list[dict[str, Any]]:
        self.queries.append((sql, params))
        upper = sql.upper()
        if "FROM ADMSUBCENTROCOSTO" in upper:
            return [dict(r) for r in self.centers]
        if "FROM CONMOVIMIENTO" in upper:
            if "AS DRIVERS" in upper:
                return [dict(r) for r in self.payroll_centers]
            if "AS EMPLOYEE_NAME" in upper:
                return [dict(r) for r in self.employees]
            if "AS CATEGORY" in upper:
                start_key = str(params[-2])
                return [dict(r) for r in self.vehicle_by_start.get(start_key, [])]
        raise AssertionError(f"Consulta no soportada por el fake: {sql[:120]}")


def _prepare(
    tmp_path: Path, *, include_days: bool = False
) -> tuple[Path, _FakeTransportDB]:
    xlsx_path = tmp_path / "freight_cargue_noviembre_2026.xlsx"
    rows = [
        _cargue_row(
            "C01 (2026-11-04 · THS 524)",
            "2026-11-04",
            "THS 524",
            2_000,
            10_000_000,
            2_000_000,
            500_000,
            800_000,
            dias=2.0 if include_days else None,
        ),
        _cargue_row(
            "C02 (2026-11-06 · IBK 845)",
            "2026-11-06",
            "IBK 845",
            6_000,
            20_000_000,
            3_000_000,
            1_000_000,
            1_500_000,
            dias=1.0 if include_days else None,
        ),
        _cargue_row(
            "C03 (2026-11-10 · THS 524)",
            "2026-11-10",
            "THS 524",
            1_000,
            5_000_000,
            1_000_000,
            0,
            400_000,
            dias=1.0 if include_days else None,
        ),
    ]
    _create_freight_xlsx(xlsx_path, rows, include_days=include_days)
    return xlsx_path, _FakeTransportDB()


def _run(
    xlsx_path: Path,
    fake: _FakeTransportDB,
    *,
    days_per_cargue: float = 1.0,
    allocation_mode: str = "daily",
) -> dict[str, Any]:
    return run_transport_cost_report(
        xlsx_path,
        db_j3=fake,
        days_per_cargue=days_per_cargue,
        allocation_mode=allocation_mode,
        config=TransportCostConfig(loading_factor=1.5),
    )


def test_load_freight_cargues_parses_por_cargue(tmp_path: Path):
    xlsx_path, _ = _prepare(tmp_path)
    cargues = load_freight_cargues(xlsx_path)
    assert len(cargues) == 3
    assert cargues[0].label == "C01 (2026-11-04 · THS 524)"
    assert cargues[0].fecha.isoformat() == "2026-11-04"
    assert cargues[0].vehiculo == "THS 524"
    assert cargues[0].ventas == pytest.approx(10_000_000.0)
    assert cargues[0].prior_estimated_cost == pytest.approx(800_000.0)
    assert cargues[0].days is None


def test_daily_cost_combines_driver_1_5x_and_vehicle_accounts(tmp_path: Path):
    xlsx_path, fake = _prepare(tmp_path)
    report = _run(xlsx_path, fake)
    summary = report["summary"]
    by_cargue = report["by_cargue"]
    by_plate = {p["vehiculo"]: p for p in report["by_plate"]}

    ths = by_plate["THS 524"]
    assert ths["driver_core_monthly"] == pytest.approx(2_700_000.0)
    assert ths["driver_standard_monthly"] == pytest.approx(4_050_000.0)
    assert ths["driver_standard_daily"] == pytest.approx(135_000.0)
    assert ths["driver_actual_monthly"] == pytest.approx(4_000_000.0)
    assert ths["vehicle_monthly_total"] == pytest.approx(1_800_000.0)
    assert ths["vehicle_daily_actual"] == pytest.approx(60_000.0)
    assert ths["vehicle_12m_daily"] == pytest.approx(33_333.3333, abs=0.01)
    assert ths["vehicle_other_total"] == pytest.approx(100_000.0)

    c01 = by_cargue[0]
    assert c01["driver_cost_allocated"] == pytest.approx(135_000.0)
    assert c01["vehicle_cost_allocated"] == pytest.approx(60_000.0)
    assert c01["total_cost_real"] == pytest.approx(195_000.0)
    assert c01["total_cost_12m"] == pytest.approx(168_333.3333, abs=0.01)
    assert c01["utilidad_despues_real"] == pytest.approx(1_805_000.0)
    assert c01["rent_despues_real_pct"] == pytest.approx(18.05)
    assert c01["cobertura_real_pct"] == pytest.approx(256.410256, abs=0.01)
    assert c01["tarifa_equilibrio_real_cop_t"] == pytest.approx(195_000.0 / 2.0)

    c02 = by_cargue[1]
    assert c02["driver_cost_allocated"] == pytest.approx(250_000.0)
    assert c02["vehicle_cost_allocated"] == pytest.approx(176_666.6667, abs=0.01)
    assert c02["total_cost_real"] == pytest.approx(426_666.6667, abs=0.01)

    assert summary["total_cost_real"] == pytest.approx(816_666.6667, abs=0.01)
    assert summary["total_cost_12m"] == pytest.approx(686_666.6667, abs=0.01)
    assert summary["monthly_cost_real_total"] == pytest.approx(18_650_000.0)
    assert summary["monthly_absorption_real_pct"] == pytest.approx(
        816_666.6667 / 18_650_000 * 100, abs=0.01
    )
    assert summary["full_month_utilidad_despues_real"] == pytest.approx(-12_650_000.0)
    assert len(report["drivers"]) == 3
    assert report["drivers"][0]["standard_daily"] == pytest.approx(
        report["drivers"][0]["core"] * 1.5 / 30
    )
    assert any("absorben solo" in w for w in report["warnings"])
    assert any("dias por cargue" in w for w in report["warnings"])
    # The query must restrict the J3 ledger to the resolved plate centers.
    vehicle_queries = [
        (sql, params) for sql, params in fake.queries if "AS CATEGORY" in sql.upper()
    ]
    assert len(vehicle_queries) == 2
    for _, params in vehicle_queries:
        assert 11 in params and 22 in params
    assert any("'CIE'" in sql for sql, _ in vehicle_queries)


def test_days_column_and_cli_days_multiply_cargue_cost(tmp_path: Path):
    xlsx_path, fake = _prepare(tmp_path, include_days=True)
    report = _run(xlsx_path, fake)
    by_cargue = report["by_cargue"]
    assert by_cargue[0]["dias"] == pytest.approx(2.0)
    assert by_cargue[0]["total_cost_real"] == pytest.approx(390_000.0)
    assert by_cargue[1]["dias"] == pytest.approx(1.0)
    assert not any("dias por cargue" in w for w in report["warnings"])
    assert report["summary"]["total_days"] == pytest.approx(4.0)

    # Reuse a no-days fixture from a separate subdirectory.
    sub = tmp_path / "sub"
    sub.mkdir()
    xlsx_no_days, fake2 = _prepare(sub)
    rep2 = _run(xlsx_no_days, fake2, days_per_cargue=2.0)
    assert rep2["by_cargue"][0]["dias"] == pytest.approx(2.0)
    assert rep2["by_cargue"][0]["total_cost_real"] == pytest.approx(390_000.0)


def test_monthly_allocation_absorbs_full_plate_month(tmp_path: Path):
    xlsx_path, fake = _prepare(tmp_path)
    report = _run(xlsx_path, fake, allocation_mode="monthly")
    summary = report["summary"]
    by_plate = {p["vehiculo"]: p for p in report["by_plate"]}
    by_cargue = report["by_cargue"]

    ths = by_plate["THS 524"]
    assert ths["monthly_absorption_real_pct"] == pytest.approx(100.0)
    # THS has two cargues of 1 day each => each gets half of the monthly cost.
    assert by_cargue[0]["total_cost_real"] == pytest.approx(
        ths["monthly_cost_real"] / 2.0
    )
    assert by_cargue[2]["total_cost_real"] == pytest.approx(
        ths["monthly_cost_real"] / 2.0
    )
    ibk = by_plate["IBK 845"]
    assert by_cargue[1]["total_cost_real"] == pytest.approx(ibk["monthly_cost_real"])
    assert summary["total_cost_real"] == pytest.approx(18_650_000.0)
    assert summary["monthly_absorption_real_pct"] == pytest.approx(100.0)
    assert not any("absorben solo" in w for w in report["warnings"])


def test_unmapped_plate_fails_closed(tmp_path: Path):
    xlsx_path = tmp_path / "freight.xlsx"
    _create_freight_xlsx(
        xlsx_path,
        [
            _cargue_row(
                "C01 (2026-11-04 · ZZZ 999)",
                "2026-11-04",
                "ZZZ 999",
                1000,
                1_000_000,
                200_000,
                50_000,
                100_000,
            )
        ],
    )
    with pytest.raises(ValueError, match="No se pudo mapear la placa"):
        run_transport_cost_report(xlsx_path, db_j3=_FakeTransportDB())


def test_renderers_export_and_cli_smoke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    xlsx_path, fake = _prepare(tmp_path)
    report = _run(xlsx_path, fake)

    md = render_markdown(report)
    assert "## 1. Resumen ejecutivo" in md
    assert "## 2. Entradas necesarias ademas de facturas" in md
    assert "## 4. Nomina por placa" in md
    assert "CONDUCTOR UNO" in md
    assert "$44.753.904" not in md  # fake fixture, not production numbers
    assert "18,05%" in md

    html_doc = render_html(report)
    assert html_doc.startswith("<!DOCTYPE html>")
    assert "Entradas necesarias ademas de facturas" in html_doc

    out_xlsx = tmp_path / "transport_cost.xlsx"
    export_xlsx(report, out_xlsx)
    wb = openpyxl.load_workbook(out_xlsx, read_only=True)
    try:
        assert {
            "Resumen",
            "Por_Cargue",
            "Por_Vehiculo",
            "Nomina_Conductores",
            "Supuestos",
        }.issubset(set(wb.sheetnames))
    finally:
        wb.close()

    assert transport_cost_cli.main(["--freight-xlsx", str(xlsx_path), "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["cargues_count"] == 3
    assert dry["plates"] == ["IBK 845", "THS 524"]

    monkeypatch.setattr(
        "business_analyzer.reports.transport_cost_report.get_database",
        lambda target=None: fake,
    )
    assert transport_cost_cli.main(["--freight-xlsx", str(xlsx_path), "--json"]) == 0
    full = json.loads(capsys.readouterr().out)
    assert full["summary"]["cargues_count"] == 3
