"""Each requester gets a new artifact. Shared cache stores content only."""

import json
import threading
import time
from pathlib import Path

import pytest

from business_analyzer.ai.bi_api import clear_report_cache, run_manager_report
from business_analyzer.ai.bi_artifacts import (
    publish_immutable_report,
    resolve_for_owner,
)
from business_analyzer.ai.bi_jobs import JobStore
from business_analyzer.ai.manager_report_routing import ManagerReportMixin


def _build(tmp_path: Path):
    calls = {"n": 0}

    def build(self, year, month, fmt, branch_document_code=None):
        del self, branch_document_code
        calls["n"] += 1
        folder = tmp_path / "bi_work" / f"gen-{calls['n']}"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "informe_noviembre_2026.html"
        path.write_text(f"contenido-{calls['n']}", encoding="utf-8")
        return {
            "status": "success",
            "year": year,
            "month": month,
            "format": fmt,
            "path": str(path),
            "message": "Noviembre 2026",
            "summary": {},
            "record_count": 1,
        }

    return calls, build


def test_two_admins_receive_distinct_authorized_artifacts(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("BI_REPORT_CACHE_SECONDS", "90")
    monkeypatch.setenv("BI_JOB_TTL_SECONDS", "3600")
    clear_report_cache()
    calls, build = _build(tmp_path)
    monkeypatch.setattr(ManagerReportMixin, "_build_manager_report", build)
    first = run_manager_report(year=2026, month=11)
    second = run_manager_report(year=2026, month=11)
    assert calls["n"] == 1
    assert first["artifact_id"] != second["artifact_id"]
    assert "path" not in first
    assert str(tmp_path) not in json.dumps(first)
    assert first["filename"].endswith(".html")
    assert first["download_url"] == f"/v1/bi/reports/files/{first['artifact_id']}"
    from business_analyzer.ai.bi_artifacts import assign_owner

    assert assign_owner(first["artifact_id"], "admin-a") is True
    assert assign_owner(second["artifact_id"], "admin-b") is True
    assert (
        resolve_for_owner(first["artifact_id"], "admin-a").read_text(encoding="utf-8")
        == "contenido-1"
    )
    assert (
        resolve_for_owner(second["artifact_id"], "admin-b").read_text(encoding="utf-8")
        == "contenido-1"
    )
    with pytest.raises(FileNotFoundError):
        resolve_for_owner(first["artifact_id"], "admin-b")
    clear_report_cache()


def test_same_admin_can_download_each_repeated_artifact(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("BI_REPORT_CACHE_SECONDS", "90")
    clear_report_cache()
    _calls, build = _build(tmp_path)
    monkeypatch.setattr(ManagerReportMixin, "_build_manager_report", build)
    from business_analyzer.ai.bi_artifacts import assign_owner

    first = run_manager_report(year=2026, month=11)
    second = run_manager_report(year=2026, month=11)
    assert assign_owner(first["artifact_id"], "admin-a") is True
    assert assign_owner(second["artifact_id"], "admin-a") is True
    assert resolve_for_owner(first["artifact_id"], "admin-a").is_file()
    assert resolve_for_owner(second["artifact_id"], "admin-a").is_file()
    clear_report_cache()


def test_cache_expiry_rebuilds_and_old_artifact_bytes_stay(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("BI_REPORT_CACHE_SECONDS", "90")
    clear_report_cache()
    calls, build = _build(tmp_path)
    monkeypatch.setattr(ManagerReportMixin, "_build_manager_report", build)
    from business_analyzer.ai import bi_api
    from business_analyzer.ai.bi_artifacts import assign_owner

    first = run_manager_report(year=2026, month=11)
    assert assign_owner(first["artifact_id"], "admin-a") is True
    key = (2026, 11, "html", None, None)
    with bi_api._report_cache_lock:
        stored, payload, content = bi_api._report_cache[key]
        bi_api._report_cache[key] = (stored - 1000, payload, content)
    second = run_manager_report(year=2026, month=11)
    assert calls["n"] == 2
    assert assign_owner(second["artifact_id"], "admin-a") is True
    assert (
        resolve_for_owner(first["artifact_id"], "admin-a").read_text(encoding="utf-8")
        == "contenido-1"
    )
    assert (
        resolve_for_owner(second["artifact_id"], "admin-a").read_text(encoding="utf-8")
        == "contenido-2"
    )
    clear_report_cache()


def test_expired_artifact_does_not_block_a_fresh_cache_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("BI_REPORT_CACHE_SECONDS", "90")
    monkeypatch.setenv("BI_JOB_TTL_SECONDS", "3600")
    clear_report_cache()
    _calls, build = _build(tmp_path)
    monkeypatch.setattr(ManagerReportMixin, "_build_manager_report", build)
    from business_analyzer.ai.bi_artifacts import assign_owner

    first = run_manager_report(year=2026, month=11)
    manifest = tmp_path / "bi_artifacts" / first["artifact_id"] / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["expires_at"] = time.time() - 10
    data["owner"] = "admin-a"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        resolve_for_owner(first["artifact_id"], "admin-a")
    second = run_manager_report(year=2026, month=11)
    assert second["artifact_id"] != first["artifact_id"]
    assert assign_owner(second["artifact_id"], "admin-b") is True
    assert resolve_for_owner(second["artifact_id"], "admin-b").is_file()
    clear_report_cache()


def test_assignment_failure_does_not_return_a_download(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    from apps.api.v1 import _remember_files

    source = tmp_path / "informe.html"
    source.write_text("privado", encoding="utf-8")
    published = publish_immutable_report(
        source, report_type="manager", owner="admin-a", request_id="1"
    )
    result = {
        "artifact_id": published["artifact_id"],
        "filename": "informe.html",
        "download_url": f"/v1/bi/reports/files/{published['artifact_id']}",
    }
    withheld = _remember_files("admin-b", result)
    assert "download_url" not in withheld
    assert "artifact_id" not in withheld
    store = JobStore(str(tmp_path / "jobs.sqlite"))
    job = store.create(kind="manager", owner="admin-b")
    store.complete(job.id, result)
    saved = store.get(job.id, "admin-b")
    assert saved is not None
    assert saved.result.get("download_url") is None
    assert store.file_allowed(published["artifact_id"], "admin-b") is False


def test_concurrent_renders_keep_separate_chart_bytes(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(
        "business_analyzer.core.config.Config.ENABLE_AI_INSIGHTS",
        False,
        raising=False,
    )

    class _Report:
        def __init__(self, **_kwargs):
            return None

        def generate(self):
            time.sleep(0.05)
            return {
                "metadata": {"record_count": 0, "phase_ms": {}},
                "formatted": {"summary": {}},
            }

    class _Charts:
        def __init__(self, data, output_dir):
            del data
            self.output_dir = Path(output_dir)

        def generate_all(self):
            self.output_dir.mkdir(parents=True, exist_ok=True)
            marker = self.output_dir / "chart.png"
            marker.write_bytes(self.output_dir.parent.name.encode())
            return {"chart": str(marker)}

    class _HTML:
        def __init__(self, data, charts, ai):
            del data, ai
            self.charts = charts

        def generate(self, target):
            chart = Path(next(iter(self.charts.values())))
            Path(target).write_bytes(b"HTML:" + chart.read_bytes())
            return str(target)

    monkeypatch.setattr(
        "business_analyzer.analysis.manager_report.ManagerSalesReport", _Report
    )
    monkeypatch.setattr(
        "business_analyzer.reports.matplotlib_charts.ReportChartGenerator", _Charts
    )
    monkeypatch.setattr(
        "business_analyzer.reports.html_generator.HTMLReportGenerator", _HTML
    )
    mixin = ManagerReportMixin()
    found: list[str] = []
    errors: list[BaseException] = []

    def run():
        try:
            result = mixin._build_manager_report(2026, 11, "html")
            found.append(str(result["path"]))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(found) == 2
    paths = [Path(item) for item in found]
    assert paths[0].parent != paths[1].parent
    for path in paths:
        body = path.read_bytes()
        assert body == b"HTML:" + path.parent.name.encode()
        published = publish_immutable_report(
            path, report_type="manager", owner=None, request_id="x"
        )
        copied = Path(published["storage_dir"]) / "charts" / "chart.png"
        assert copied.read_bytes() == path.parent.name.encode()
