"""R31.1: manager report cache, correlation, failures, and concurrency."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from business_analyzer.ai.bi_api import clear_report_cache, run_manager_report
from business_analyzer.ai.manager_report_routing import ManagerReportMixin


def _fake_builder(tmp_path: Path, counter: dict[str, int]):
    lock = threading.Lock()

    def build(self, year, month, fmt, branch_document_code=None):
        del self, branch_document_code
        with lock:
            counter["n"] += 1
            n = counter["n"]
        folder = tmp_path / "bi_work" / f"gen-{n}"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"informe_{year}_{month}.html"
        path.write_text(f"report-{n}", encoding="utf-8")
        return {
            "status": "success",
            "year": year,
            "month": month,
            "format": fmt,
            "path": str(path),
            "message": "Informe listo",
            "summary": {},
            "record_count": 1,
            "phase_ms": {"report_generate": 1, "render": 1},
        }

    return build


def test_five_cold_and_five_warm_manager_reports_succeed(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("BI_REPORT_CACHE_SECONDS", "90")
    clear_report_cache()
    counter = {"n": 0}
    monkeypatch.setattr(
        ManagerReportMixin,
        "_build_manager_report",
        _fake_builder(tmp_path, counter),
    )

    cold = []
    for _ in range(5):
        clear_report_cache()
        cold.append(run_manager_report(year=2026, month=11))
    assert all(item["status"] == "success" for item in cold)
    assert all(item["cache"]["hit"] is False for item in cold)
    assert len({item["request_id"] for item in cold}) == 5
    assert len({item["artifact_id"] for item in cold}) == 5
    assert counter["n"] == 5

    warm = [run_manager_report(year=2026, month=11) for _ in range(5)]
    assert all(item["status"] == "success" for item in warm)
    assert all(item["cache"]["hit"] is True for item in warm)
    assert len({item["request_id"] for item in warm}) == 5
    assert len({item["artifact_id"] for item in warm}) == 5
    assert counter["n"] == 5
    assert all(isinstance(item["duration_ms"], int) for item in cold + warm)
    clear_report_cache()


def test_invalid_manager_period_is_controlled_rejection(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    called = []
    monkeypatch.setattr(
        ManagerReportMixin,
        "_build_manager_report",
        lambda self, *args, **kwargs: called.append(True),
    )
    result = run_manager_report(year=2026, month=13)
    assert result["ok"] is False
    assert result["failure_kind"] == "invalid_request"
    assert result["request_id"]
    assert "Periodo inválido" in result["error"]
    assert called == []


def test_manager_provider_failure_is_sanitized_and_classified(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("BI_REPORT_CACHE_SECONDS", "90")
    clear_report_cache()

    def boom(self, *args, **kwargs):
        raise TimeoutError("secret provider body and sql must not leak")

    monkeypatch.setattr(ManagerReportMixin, "_build_manager_report", boom)
    result = run_manager_report(year=2026, month=11)
    assert result["type"] == "error"
    assert result["ok"] is False
    assert result["failure_kind"] == "timeout"
    assert "secret provider body" not in str(result)
    assert result["request_id"]
    assert result["cache"]["hit"] is False
    clear_report_cache()


def test_concurrent_manager_reports_have_distinct_artifacts(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("BI_REPORT_CACHE_SECONDS", "0")
    clear_report_cache()
    counter = {"n": 0}
    monkeypatch.setattr(
        ManagerReportMixin,
        "_build_manager_report",
        _fake_builder(tmp_path, counter),
    )
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait(timeout=5)
        return run_manager_report(year=2026, month=11)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: worker(), range(2)))
    assert all(item["status"] == "success" for item in results)
    assert len({item["artifact_id"] for item in results}) == 2
    assert len({item["request_id"] for item in results}) == 2
    clear_report_cache()
