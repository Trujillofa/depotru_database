"""Tests for the monthly scheduled transport cost wrapper and units."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from business_analyzer.reports import transport_cost_monthly as monthly


def _write_minimal_freight(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Por_Cargue"
    ws.append(["Cargue", "Fecha", "Vehiculo", "Ventas_netas", "Flete_cobrado"])
    ws.append(["C01 (2026-11-04 · THS 524)", "2026-11-04", "THS 524", 1000, 100])
    wb.save(path)
    wb.close()


def test_previous_month_and_target_period():
    assert monthly.previous_month(date(2026, 1, 15)) == (2025, 12)
    assert monthly.previous_month(date(2026, 12, 16)) == (2026, 11)
    assert monthly.resolve_target_period(today=date(2026, 12, 16)) == (2026, 11)
    assert monthly.resolve_target_period(2026, 11) == (2026, 11)
    assert monthly.resolve_target_period(month=11, today=date(2026, 12, 16)) == (
        2026,
        11,
    )
    with pytest.raises(ValueError, match="month"):
        monthly.resolve_target_period(2026, 13)
    with pytest.raises(ValueError, match="year"):
        monthly.resolve_target_period(1999, 1)


def test_discover_trip_log_conventional_names(tmp_path: Path):
    assert monthly.discover_trip_log(tmp_path, 2026, 11) is None
    csv_log = tmp_path / "trip_log_noviembre_2026.csv"
    csv_log.write_text("Cargue,Dias\nC01,2\n", encoding="utf-8")
    assert monthly.discover_trip_log(tmp_path, 2026, 11) == csv_log
    xlsx_log = tmp_path / "trip_log_noviembre_2026.xlsx"
    xlsx_log.write_bytes(b"x")
    with pytest.raises(ValueError, match="varios logs de viajes"):
        monthly.discover_trip_log(tmp_path, 2026, 11)


def test_monthly_main_forwards_discovered_inputs_and_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    freight = monthly.default_freight_workbook(tmp_path, 2026, 11)
    _write_minimal_freight(freight)
    trip_log = tmp_path / "trip_log_noviembre_2026.csv"
    trip_log.write_text("Cargue,Dias\nC01,2\n", encoding="utf-8")
    output_dir = tmp_path / "salida"
    captured: dict[str, Any] = {}

    def fake_cli(args: list[str]) -> int:
        captured["args"] = args
        return 0

    monkeypatch.setattr(monthly.transport_cost_cli, "main", fake_cli)
    rc = monthly.main(
        [
            "--year",
            "2026",
            "--month",
            "11",
            "--input-dir",
            str(tmp_path),
            "--output-dir",
            str(output_dir),
            "--working-days",
            "22",
            "--loading-factor",
            "1.6",
            "--format",
            "md,html",
        ]
    )
    assert rc == 0
    args = captured["args"]
    assert args[args.index("--freight-xlsx") + 1] == str(freight)
    assert args[args.index("--trip-log") + 1] == str(trip_log)
    assert args[args.index("--output-dir") + 1] == str(output_dir)
    assert args[args.index("--prefix") + 1] == "transport_cost_cargue_noviembre_2026"
    assert args[args.index("--format") + 1] == "md,html"
    assert args[args.index("--working-days") + 1] == "22"
    assert args[args.index("--loading-factor") + 1] == "1.6"


def test_monthly_main_dry_run_uses_period_and_trip_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    freight = monthly.default_freight_workbook(tmp_path, 2026, 11)
    _write_minimal_freight(freight)
    trip_log = tmp_path / "trip_log_noviembre_2026.csv"
    trip_log.write_text("Cargue,Dias\nC01,2\n", encoding="utf-8")
    rc = monthly.main(
        [
            "--year",
            "2026",
            "--month",
            "11",
            "--input-dir",
            str(tmp_path),
            "--output-dir",
            str(tmp_path / "out"),
            "--dry-run",
        ]
    )
    assert rc == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["mode"] == "dry_run"
    assert preview["cargues_count"] == 1
    assert preview["trip_log_rows"] == 1
    assert preview["trip_log_total_days"] == pytest.approx(2.0)


def test_monthly_main_missing_workbook_and_no_trip_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    rc = monthly.main(["--year", "2026", "--month", "11", "--input-dir", str(tmp_path)])
    assert rc == 2
    assert "No existe el reporte de flete" in capsys.readouterr().err

    freight = monthly.default_freight_workbook(tmp_path, 2026, 11)
    _write_minimal_freight(freight)
    (tmp_path / "trip_log_noviembre_2026.csv").write_text(
        "Cargue,Dias\nC01,2\n", encoding="utf-8"
    )
    captured: dict[str, list[str]] = {}
    monkeypatch.setattr(
        monthly.transport_cost_cli,
        "main",
        lambda args: captured.setdefault("args", args) and 0,
    )
    rc = monthly.main(
        [
            "--year",
            "2026",
            "--month",
            "11",
            "--input-dir",
            str(tmp_path),
            "--output-dir",
            str(tmp_path / "out"),
            "--no-trip-log",
        ]
    )
    assert rc == 0
    assert "--trip-log" not in captured["args"]


def test_transport_cost_systemd_units_and_installer():
    repo = Path(__file__).resolve().parents[2]
    service = (repo / "deploy/systemd/depotru-transport-cost.service").read_text(
        encoding="utf-8"
    )
    timer = (repo / "deploy/systemd/depotru-transport-cost.timer").read_text(
        encoding="utf-8"
    )
    exec_line = next(
        raw for raw in service.splitlines() if raw.startswith("ExecStart=")
    )
    assert "scripts/reports/run_scheduled_transport_cost_report.py" in exec_line
    assert "EnvironmentFile=-%h/.config/depotru/transport-cost.env" in service
    assert "OnCalendar=*-*-02 06:30:00 America/Bogota" in timer
    installer = (repo / "scripts/ops/install_transport_cost_timer.sh").read_text(
        encoding="utf-8"
    )
    assert "depotru-transport-cost.timer" in installer
    assert "ENABLE=0" in installer
    assert (repo / "scripts/reports/run_scheduled_transport_cost_report.py").is_file()
