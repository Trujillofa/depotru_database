"""Tests for the real transport cost report (Contabilidad + Nómina)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from business_analyzer.core import transport_cost_cli
from business_analyzer.reports.transport_cost_report import (
    FreightCargueInput,
    TransportCostConfig,
    TripDayLogEntry,
    export_xlsx,
    infer_trip_days,
    load_freight_cargues,
    load_trip_day_log,
    parse_toll_date,
    render_html,
    render_markdown,
    resolve_trip_day_log,
    run_transport_cost_report,
    working_days_in_month,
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
            {"center_id": 99, "center_name": "VEHICULOS"},
        ]
        plate_payroll = [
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
        generic_payroll = {
            "center_id": 99,
            "drivers": 0,
            "sueldo": 0.0,
            "horas_extras": 0.0,
            "auxilio": 0.0,
            "core": 0.0,
        }
        self.payroll_by_start: dict[str, list[dict[str, Any]]] = {
            "2026-11-01": plate_payroll
            + [{**generic_payroll, "nomina_total": 2_200_000.0}],
            "2025-12-01": [{**generic_payroll, "nomina_total": 22_800_000.0}],
        }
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
                {"center_id": 99, "category": "otros", "net_cop": 100_000},
            ],
            "2025-12-01": [
                {"center_id": 22, "category": "combustible", "net_cop": 8_000_000},
                {"center_id": 22, "category": "mantenimiento", "net_cop": 4_000_000},
                {"center_id": 11, "category": "combustible", "net_cop": 24_000_000},
                {"center_id": 11, "category": "mantenimiento", "net_cop": 12_000_000},
                {"center_id": 99, "category": "otros", "net_cop": 1_200_000},
            ],
        }
        posted = "2026-11-30"
        self.tolls = [
            # C01 (04/11): ida 05, regreso 06 -> 2 dias.
            {
                "center_id": 22,
                "fecha": posted,
                "detalle": "THS524 PEAJE LOS CAUCHOS 05-11-2026",
            },
            {
                "center_id": 22,
                "fecha": posted,
                "detalle": "THS524 PEAJE LOS CAUCHOS 06-11-2026",
            },
            # C03 (10/11): separador doble -> 11/11, 1 dia.
            {
                "center_id": 22,
                "fecha": posted,
                "detalle": "THS524 PEAJE ALTAMIRA 11--11-2026",
            },
            # Fecha futura mal digitada: 20-12 registrado en noviembre -> 20/11.
            {
                "center_id": 22,
                "fecha": posted,
                "detalle": "THS524 PEAJE NEIVA 20-12-2026",
            },
            {"center_id": 22, "fecha": posted, "detalle": "THS524 PEAJE SIN FECHA"},
            # IBK 845: viaje fuera de la ventana de su cargue (06/11).
            {
                "center_id": 11,
                "fecha": posted,
                "detalle": "IBK845 PEAJE PATA 29-11-2026",
            },
        ]
        self.depreciation = 2_300_000

    def execute_query(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> list[dict[str, Any]]:
        self.queries.append((sql, params))
        upper = sql.upper()
        if "FROM ADMSUBCENTROCOSTO" in upper:
            return [dict(r) for r in self.centers]
        if "FROM CONMOVIMIENTO" in upper:
            if "AS DEPRECIATION_COP" in upper:
                return [{"depreciation_cop": self.depreciation}]
            if "AS DETALLE" in upper:
                return [dict(r) for r in self.tolls]
            if "AS DRIVERS" in upper:
                start_key = str(params[-2])
                return [dict(r) for r in self.payroll_by_start.get(start_key, [])]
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


WORKING_DAYS_NOV_2026 = 23  # 30 - 5 domingos - festivos 2 y 16 de noviembre


def _run(
    xlsx_path: Path,
    fake: _FakeTransportDB,
    *,
    days_per_cargue: float = 1.0,
    trip_log: str | Path | None = None,
) -> dict[str, Any]:
    return run_transport_cost_report(
        xlsx_path,
        db_j3=fake,
        days_per_cargue=days_per_cargue,
        trip_log=trip_log,
        config=TransportCostConfig(loading_factor=1.5),
    )


def test_working_days_skip_sundays_and_colombian_holidays():
    assert working_days_in_month(2026, 11) == WORKING_DAYS_NOV_2026


def test_parse_toll_date_tolerates_ledger_typos():
    posted = date(2026, 11, 30)
    assert parse_toll_date("THS524 PEAJE PATA 10-11-2026", posted) == date(2026, 11, 10)
    assert parse_toll_date("PEAJE LABERINTO 28--10-2026", posted) == date(2026, 10, 28)
    # Fecha posterior al registro: se lleva al mes de registro.
    assert parse_toll_date("PEAJE ALTAMIRA 25-12-2026", posted) == date(2026, 11, 25)
    assert parse_toll_date("SZU179 ALTAMIRA 30/11/2026", posted) == date(2026, 11, 30)
    assert parse_toll_date("PEAJE SIN FECHA", posted) is None
    assert parse_toll_date("PEAJE 31-02-2026", posted) is None


def _cargue(label: str, fecha: date, plate: str = "GQZ 734") -> FreightCargueInput:
    return FreightCargueInput(
        label=label,
        fecha=fecha,
        vehiculo=plate,
        physical_kg=0.0,
        billable_kg=0.0,
        ventas=1.0,
        utilidad_antes=0.0,
        rent_antes_pct=0.0,
        flete_cobrado=0.0,
        recommended_fee=0.0,
        prior_estimated_cost=0.0,
    )


def test_infer_trip_days_clusters_consecutive_tolls():
    d = lambda day: date(2026, 11, day)  # noqa: E731
    passes = {"GQZ 734": {d(3): 3, d(4): 3, d(23): 3, d(24): 3, d(30): 3}}
    cargues = [
        _cargue("C1", d(2)),  # peajes 03-04 -> 2 dias
        _cargue("C2", d(21)),  # sábado; peajes 23-24 -> 2 dias
        _cargue("C3", d(28)),  # peajes 30 con pasos impares -> +1 dia retorno
        _cargue("C4", d(10)),  # sin peajes en la ventana
    ]
    out = infer_trip_days(cargues, passes, d(30))
    assert out[0][0] == pytest.approx(2.0)
    assert out[1][0] == pytest.approx(2.0)
    assert out[2][0] == pytest.approx(2.0)
    assert "retorno" in out[2][1]
    assert out[3][0] is None


def test_infer_trip_days_stops_at_next_cargue_and_splits_shared_trip():
    d = lambda day: date(2026, 11, day)  # noqa: E731
    passes = {"THQ 643": {d(13): 2, d(14): 2, d(15): 2}}
    # El siguiente cargue (14/11) corta el viaje del primero.
    out = infer_trip_days(
        [_cargue("A", d(12), "THQ 643"), _cargue("B", d(14), "THQ 643")],
        passes,
        d(30),
    )
    assert out[0][0] == pytest.approx(1.0)
    assert out[1][0] == pytest.approx(2.0)
    # Dos cargues de la misma placa y fecha comparten el viaje.
    shared = infer_trip_days(
        [_cargue("A", d(12), "THQ 643"), _cargue("B", d(12), "THQ 643")],
        passes,
        d(30),
    )
    assert shared[0][0] == pytest.approx(1.5)
    assert shared[1][0] == pytest.approx(1.5)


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


def test_cost_uses_toll_days_working_days_and_generic_center(tmp_path: Path):
    xlsx_path, fake = _prepare(tmp_path)
    report = _run(xlsx_path, fake)
    summary = report["summary"]
    by_cargue = report["by_cargue"]
    by_plate = {p["vehiculo"]: p for p in report["by_plate"]}
    wd = WORKING_DAYS_NOV_2026
    assert report["meta"]["working_days"] == wd

    ths = by_plate["THS 524"]
    assert ths["driver_core_monthly"] == pytest.approx(2_700_000.0)
    assert ths["driver_standard_monthly"] == pytest.approx(4_050_000.0)
    assert ths["driver_standard_daily"] == pytest.approx(4_050_000.0 / wd)
    assert ths["driver_actual_monthly"] == pytest.approx(4_000_000.0)
    assert ths["vehicle_monthly_total"] == pytest.approx(1_800_000.0)
    assert ths["vehicle_daily_actual"] == pytest.approx(1_800_000.0 / wd)
    assert ths["vehicle_12m_daily"] == pytest.approx(1_000_000.0 / wd)
    assert ths["vehicle_other_total"] == pytest.approx(100_000.0)
    # Peajes 05, 06, 11 y 20 (fecha corregida) -> 4 dias en carretera.
    assert ths["road_days_month"] == 4
    ibk = by_plate["IBK 845"]
    assert ibk["road_days_month"] == 1
    # Centro VEHICULOS: 100.000 clase 5 + 2.200.000 nomina, repartido 4/5 y 1/5.
    assert summary["generic_month_total"] == pytest.approx(2_300_000.0)
    assert ths["generic_monthly"] == pytest.approx(1_840_000.0)
    assert ibk["generic_monthly"] == pytest.approx(460_000.0)
    # 12m: (1.200.000 + 22.800.000) / 12 = 2.000.000.
    assert summary["generic_12m_monthly_avg"] == pytest.approx(2_000_000.0)
    assert ths["generic_12m_monthly"] == pytest.approx(1_600_000.0)

    c01, c02, c03 = by_cargue
    assert (c01["dias"], c01["dias_fuente"]) == (2.0, "peajes")
    assert "05/11,06/11" in c01["viaje_peajes"]
    assert (c03["dias"], c03["dias_fuente"]) == (1.0, "peajes")
    assert (c02["dias"], c02["dias_fuente"]) == (1.0, "defecto")

    ths_day = (4_050_000.0 + 1_800_000.0 + 1_840_000.0) / wd
    assert c01["total_cost_real"] == pytest.approx(2 * ths_day)
    assert c01["total_cost_real"] == pytest.approx(668_695.652, abs=0.01)
    assert c01["pct_ventas_real"] == pytest.approx(2 * ths_day / 10_000_000 * 100)
    assert c01["total_cost_12m"] == pytest.approx(
        2 * (4_050_000.0 + 1_000_000.0 + 1_600_000.0) / wd
    )
    assert c01["pct_ventas_prior"] == pytest.approx(8.0)
    assert c01["rent_despues_real_pct"] == pytest.approx(
        (2_000_000 - 2 * ths_day) / 10_000_000 * 100
    )
    ibk_day = (7_500_000.0 + 5_300_000.0 + 460_000.0) / wd
    assert c02["total_cost_real"] == pytest.approx(ibk_day)

    total = 3 * ths_day + ibk_day
    assert summary["total_cost_real"] == pytest.approx(total)
    assert summary["total_cost_real"] == pytest.approx(1_579_565.217, abs=0.01)
    assert summary["pct_ventas_real"] == pytest.approx(total / 35_000_000 * 100)
    assert summary["pct_ventas_neto_flete_real"] == pytest.approx(
        (total - 1_500_000) / 35_000_000 * 100
    )
    assert summary["days_source_counts"] == {
        "viajes": 0,
        "archivo": 0,
        "peajes": 2,
        "defecto": 1,
    }
    # Depreciacion fuera de flota: 2.300.000 / 2 centros de placa / 23 dias.
    dep_day = 2_300_000 / 2 / wd
    assert summary["depreciation_unallocated_month"] == pytest.approx(2_300_000.0)
    assert summary["depreciation_sensitivity_total"] == pytest.approx(4 * dep_day)
    assert summary["pct_ventas_real_con_depreciacion"] == pytest.approx(
        (total + 4 * dep_day) / 35_000_000 * 100
    )

    assert report["drivers"][0]["standard_daily"] == pytest.approx(
        report["drivers"][0]["core"] * 1.5 / wd
    )
    warnings = report["warnings"]
    assert any("dia(s) por defecto" in w and "C02" in w for w in warnings)
    assert any("THS 524: 4 dia(s) con peajes" in w for w in warnings)
    assert any("IBK 845" in w and "supera 1.5x" in w for w in warnings)
    assert any("Depreciacion de equipo de transporte" in w for w in warnings)
    # Plate + generic centers are restricted in the ledger query.
    vehicle_queries = [
        (sql, params) for sql, params in fake.queries if "AS CATEGORY" in sql.upper()
    ]
    assert len(vehicle_queries) == 2
    for _, params in vehicle_queries:
        assert {11, 22, 99} <= set(params)
    assert any("'CIE'" in sql for sql, _ in vehicle_queries)


def test_trip_log_overrides_dias_and_toll_days(tmp_path: Path):
    xlsx_path, fake = _prepare(tmp_path, include_days=True)
    trip_log = tmp_path / "trip_log_noviembre_2026.csv"
    trip_log.write_text(
        "Cargue,Vehiculo,Fecha,Dias\n" "C01,THS 524,2026-11-04,3\n" "C02,,,2\n",
        encoding="utf-8",
    )
    entries = load_trip_day_log(trip_log)
    assert [(entry.cargue, entry.dias) for entry in entries] == [
        ("C01", 3.0),
        ("C02", 2.0),
    ]
    report = _run(xlsx_path, fake, trip_log=trip_log)
    by_cargue = report["by_cargue"]
    assert [(row["dias"], row["dias_fuente"]) for row in by_cargue] == [
        (3.0, "viajes"),
        (2.0, "viajes"),
        (1.0, "archivo"),
    ]
    assert by_cargue[0]["viaje_peajes"] == "log de viajes"
    summary = report["summary"]
    assert summary["days_source_counts"] == {
        "viajes": 2,
        "archivo": 1,
        "peajes": 0,
        "defecto": 0,
    }
    assert summary["total_days"] == pytest.approx(6.0)
    assert report["meta"]["trip_log"] == str(trip_log)
    assert report["meta"]["trip_log_rows"] == 2
    ths = next(p for p in report["by_plate"] if p["vehiculo"] == "THS 524")
    ths_day = (
        ths["driver_standard_monthly"]
        + ths["vehicle_monthly_total"]
        + ths["generic_monthly"]
    ) / WORKING_DAYS_NOV_2026
    assert by_cargue[0]["total_cost_real"] == pytest.approx(3 * ths_day)


def test_trip_log_xlsx_loader_and_date_plate_split(tmp_path: Path):
    trip_log = tmp_path / "trip_log_noviembre_2026.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Viajes"
    ws.append(["Log de viajes despachos"])
    ws.append(["Cargue", "Dias"])
    ws.append(["C03", 2.5])
    wb.save(trip_log)
    wb.close()
    entries = load_trip_day_log(trip_log)
    assert [(entry.cargue, entry.dias) for entry in entries] == [("C03", 2.5)]

    d = date(2026, 11, 4)
    cargues = [
        _cargue("A", d, "THS 524"),
        _cargue("B", d, "THS 524"),
        _cargue("C", date(2026, 11, 5), "THS 524"),
    ]
    shared = [
        TripDayLogEntry(
            row_number=2,
            fecha=d,
            vehiculo="THS 524",
            dias=5.0,
        )
    ]
    assert resolve_trip_day_log(cargues, shared) == {0: 2.5, 1: 2.5}


def test_trip_log_fails_closed_on_bad_rows(tmp_path: Path):
    bad_days = tmp_path / "bad_days.csv"
    bad_days.write_text("Cargue,Dias\nC01,0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mayor a cero"):
        load_trip_day_log(bad_days)

    missing_cols = tmp_path / "missing.csv"
    missing_cols.write_text("Cargue,Fecha\nC01,2026-11-04\n", encoding="utf-8")
    with pytest.raises(ValueError, match="columna Dias"):
        load_trip_day_log(missing_cols)

    cargues_dir = tmp_path / "cargues"
    cargues_dir.mkdir()
    xlsx_path, _ = _prepare(cargues_dir)
    cargues = load_freight_cargues(xlsx_path)
    with pytest.raises(ValueError, match="no existe en Por_Cargue"):
        resolve_trip_day_log(
            cargues,
            [TripDayLogEntry(row_number=2, cargue="C99", dias=1.0)],
        )
    with pytest.raises(ValueError, match="no existe cargue"):
        resolve_trip_day_log(
            cargues,
            [
                TripDayLogEntry(
                    row_number=2,
                    fecha=date(2026, 11, 7),
                    vehiculo="THS 524",
                    dias=1.0,
                )
            ],
        )
    with pytest.raises(ValueError, match="no coincide con el cargue"):
        resolve_trip_day_log(
            cargues,
            [
                TripDayLogEntry(
                    row_number=2,
                    cargue="C01",
                    vehiculo="IBK 845",
                    dias=1.0,
                )
            ],
        )


def test_days_column_overrides_tolls_and_default_days(tmp_path: Path):
    xlsx_path, fake = _prepare(tmp_path, include_days=True)
    report = _run(xlsx_path, fake)
    by_cargue = report["by_cargue"]
    assert [r["dias_fuente"] for r in by_cargue] == ["archivo"] * 3
    assert by_cargue[0]["dias"] == pytest.approx(2.0)
    assert not any("dia(s) por defecto" in w for w in report["warnings"])
    assert report["summary"]["total_days"] == pytest.approx(4.0)

    sub = tmp_path / "sub"
    sub.mkdir()
    xlsx_no_days, fake2 = _prepare(sub)
    fake2.tolls = []
    rep2 = _run(xlsx_no_days, fake2, days_per_cargue=2.0)
    assert [r["dias_fuente"] for r in rep2["by_cargue"]] == ["defecto"] * 3
    assert rep2["by_cargue"][0]["dias"] == pytest.approx(2.0)
    # Sin peajes en la flota, el centro generico se reparte por igual.
    plates = {p["vehiculo"]: p for p in rep2["by_plate"]}
    assert plates["THS 524"]["generic_monthly"] == pytest.approx(1_150_000.0)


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
    assert "## 6. Resultado por cargue" in md
    assert "% ventas" in md
    assert "peajes: peajes 05/11,06/11" in md

    html_doc = render_html(report)
    assert html_doc.startswith("<!DOCTYPE html>")
    assert "Entradas necesarias ademas de facturas" in html_doc
    assert "Costo transporte % ventas" in html_doc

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

    trip_log = tmp_path / "trip_log.csv"
    trip_log.write_text("Cargue,Dias\nC01,3\n", encoding="utf-8")
    assert (
        transport_cost_cli.main(
            [
                "--freight-xlsx",
                str(xlsx_path),
                "--trip-log",
                str(trip_log),
                "--dry-run",
            ]
        )
        == 0
    )
    dry_log = json.loads(capsys.readouterr().out)
    assert dry_log["trip_log_rows"] == 1
    assert dry_log["trip_log_cargues_matched"] == 1
    assert dry_log["trip_log_total_days"] == pytest.approx(3.0)

    monkeypatch.setattr(
        "business_analyzer.reports.transport_cost_report.get_database",
        lambda target=None: fake,
    )
    assert (
        transport_cost_cli.main(
            [
                "--freight-xlsx",
                str(xlsx_path),
                "--trip-log",
                str(trip_log),
                "--json",
            ]
        )
        == 0
    )
    full = json.loads(capsys.readouterr().out)
    assert full["summary"]["cargues_count"] == 3
    assert full["by_cargue"][0]["dias_fuente"] == "viajes"
    assert full["by_cargue"][0]["dias"] == pytest.approx(3.0)
