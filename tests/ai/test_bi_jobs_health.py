"""Background jobs, health, and alert delivery stay bounded."""

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from business_analyzer.ai.bi_alerts import evaluate_alerts
from business_analyzer.ai.bi_jobs import JobRunner, JobStore, reset_job_runner


@pytest.fixture
def store(tmp_path: Path) -> JobStore:
    return JobStore(str(tmp_path / "jobs.sqlite"))


def test_job_succeeds_and_hides_other_owners(store: JobStore):
    runner = JobRunner(store, max_concurrent=2)
    done = threading.Event()

    def _run(progress):
        progress(40, "Consultando")
        done.set()
        return {"status": "success", "phase_ms": {"report_generate": 5}}

    job = runner.submit("manager", "owner-a", _run)
    assert done.wait(2)
    for _ in range(50):
        current = store.get(job.id, "owner-a")
        if current and current.status == "succeeded":
            break
        threading.Event().wait(0.02)
    current = store.get(job.id, "owner-a")
    assert current is not None
    assert current.status == "succeeded"
    assert current.result["status"] == "success"
    assert store.get(job.id, "owner-b") is None


def test_job_failure_is_spanish_and_omits_the_exception(store: JobStore):
    runner = JobRunner(store, max_concurrent=1)

    def _run(_progress):
        raise RuntimeError("password=secret-value")

    job = runner.submit("kpi", "owner-a", _run)
    for _ in range(50):
        current = store.get(job.id, "owner-a")
        if current and current.status == "failed":
            break
        threading.Event().wait(0.02)
    current = store.get(job.id, "owner-a")
    assert current is not None
    assert current.status == "failed"
    assert "secret-value" not in (current.error or "")
    assert "informe" in (current.error or "").lower()


def test_queued_job_can_be_cancelled_and_old_results_expire(
    store: JobStore, monkeypatch: pytest.MonkeyPatch
):
    release = threading.Event()
    started = threading.Event()

    def _block(_progress):
        started.set()
        release.wait(2)
        return {"ok": True}

    runner = JobRunner(store, max_concurrent=1)
    first = runner.submit("manager", "owner-a", _block)
    assert started.wait(2)
    second = runner.submit("rotacion", "owner-a", lambda _progress: {"ok": True})
    assert store.get(second.id, "owner-a").status == "queued"
    assert store.cancel(second.id, "owner-a") is True
    assert store.get(second.id, "owner-a").status == "cancelled"
    release.set()
    monkeypatch.setenv("BI_JOB_TTL_SECONDS", "0")
    assert store.get(first.id, "owner-a") is not None
    # ttl 0 expires every finished job on the next read
    for _ in range(50):
        current = store.get(first.id, "owner-a")
        if current and current.status in {"succeeded", "expired"}:
            break
        threading.Event().wait(0.02)
    expired = store.get(first.id, "owner-a")
    assert expired is not None
    assert expired.status == "expired"
    assert expired.result is None


def test_alerts_do_not_send_unless_explicitly_enabled(monkeypatch: pytest.MonkeyPatch):
    called = []

    def _open(*_args, **_kwargs):
        called.append(True)
        raise AssertionError("webhook called")

    monkeypatch.setattr("urllib.request.urlopen", _open)
    monkeypatch.setenv("BI_ALERTS_WEBHOOK", "http://127.0.0.1:9/hook")
    monkeypatch.delenv("BI_ALERTS_SEND", raising=False)
    alerts = evaluate_alerts(
        {
            "counts": {"ask_total": 10, "ask_failure": 9},
            "latency": {"report_manager_ms": {"p50_ms": 10, "n": 1, "max_ms": 10}},
        }
    )
    assert alerts and called == []


def test_health_and_background_manager_routes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv(
        "PLATFORM_API_KEYS",
        "saleskey:sales,bikey:bi,b2bkey:b2b",
    )
    monkeypatch.setenv("BI_JOB_DB", str(tmp_path / "jobs.sqlite"))
    monkeypatch.setenv("BI_HEALTH_PROBE_DB", "0")
    monkeypatch.setenv("BI_REPORT_CACHE_SECONDS", "0")
    reset_job_runner()
    from apps.api.bff import create_app
    from business_analyzer.ai import bi_api

    monkeypatch.setattr(
        bi_api,
        "run_manager_report",
        lambda **_kwargs: {"status": "success", "phase_ms": {"report_generate": 3}},
    )
    client = TestClient(create_app())
    denied = client.get(
        "/v1/bi/health", headers={"X-API-Key": "saleskey", "X-Audience": "sales"}
    )
    assert denied.status_code == 403
    health = client.get(
        "/v1/bi/health", headers={"X-API-Key": "bikey", "X-Audience": "bi"}
    )
    assert health.status_code == 200
    body = health.json()
    assert body["llm_called"] is False
    sync = client.post(
        "/v1/bi/reports/manager",
        headers={"X-API-Key": "bikey", "X-Audience": "bi"},
        json={"year": 2026, "month": 11, "background": False},
    )
    assert sync.status_code == 200
    assert sync.json()["result"]["status"] == "success"
    disabled = client.post(
        "/v1/bi/reports/manager",
        headers={"X-API-Key": "bikey", "X-Audience": "bi"},
        json={"year": 2026, "month": 11, "background": True},
    )
    assert disabled.status_code == 403
    monkeypatch.setenv("BI_JOBS_ENABLED", "1")
    monkeypatch.setenv("BI_ACTOR_SECRET", "actor-secret")
    unsigned = client.post(
        "/v1/bi/reports/manager",
        headers={"X-API-Key": "bikey", "X-Audience": "bi", "X-User-Id": "alice"},
        json={"year": 2026, "month": 11, "background": True},
    )
    assert unsigned.status_code == 401


def _actor(actor_id: str) -> dict[str, str]:
    from business_analyzer.ai.bi_actor import sign_actor

    exp = int(time.time()) + 120
    return {
        "X-API-Key": "bikey",
        "X-Audience": "bi",
        "X-BI-Actor-Id": actor_id,
        "X-BI-Actor-Exp": str(exp),
        "X-BI-Actor-Mac": sign_actor(actor_id, "actor-secret", exp),
    }


def test_two_users_share_a_service_key_without_sharing_jobs(monkeypatch, tmp_path):
    monkeypatch.setenv("PLATFORM_API_KEYS", "saleskey:sales,bikey:bi,b2bkey:b2b")
    monkeypatch.setenv("BI_JOB_DB", str(tmp_path / "jobs.sqlite"))
    monkeypatch.setenv("BI_JOBS_ENABLED", "1")
    monkeypatch.setenv("BI_ACTOR_SECRET", "actor-secret")
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    reset_job_runner()
    from apps.api.bff import create_app
    from business_analyzer.ai import bi_api

    report = tmp_path / "informe.html"
    report.write_text("<html>primero</html>", encoding="utf-8")

    def _report(**_kwargs):
        from business_analyzer.ai.bi_artifacts import publish_immutable_report

        published = publish_immutable_report(
            report, report_type="manager", owner=None, request_id="job"
        )
        return {
            "status": "success",
            "artifact_id": published["artifact_id"],
            "filename": published["friendly_name"],
            "download_url": f"/v1/bi/reports/files/{published['artifact_id']}",
        }

    monkeypatch.setattr(bi_api, "run_manager_report", _report)
    client = TestClient(create_app())
    created = client.post(
        "/v1/bi/reports/manager",
        headers=_actor("user-a"),
        json={"year": 2026, "month": 11, "background": True},
    )
    assert created.status_code == 202
    job_id = created.json()["job"]["id"]
    for _ in range(50):
        polled = client.get(f"/v1/bi/jobs/{job_id}", headers=_actor("user-a"))
        if polled.json()["job"]["status"] == "succeeded":
            break
    assert polled.status_code == 200
    other = client.get(f"/v1/bi/jobs/{job_id}", headers=_actor("user-b"))
    assert other.status_code == 404
    artifact_id = polled.json()["job"]["result"]["artifact_id"]
    download = client.get(
        f"/v1/bi/reports/files/{artifact_id}", headers=_actor("user-a")
    )
    assert download.status_code == 200
    assert download.content == b"<html>primero</html>"
    report.write_text("<html>despues</html>", encoding="utf-8")
    again = client.get(f"/v1/bi/reports/files/{artifact_id}", headers=_actor("user-a"))
    assert again.content == b"<html>primero</html>"
    stolen = client.get(f"/v1/bi/reports/files/{artifact_id}", headers=_actor("user-b"))
    assert stolen.status_code == 404
    predictable = client.get(
        f"/v1/bi/reports/files/{report.name}", headers=_actor("user-a")
    )
    assert predictable.status_code == 404
    cancelled = client.delete(f"/v1/bi/jobs/{job_id}", headers=_actor("user-b"))
    assert cancelled.status_code == 404


def test_restart_reads_the_same_owner_and_expiry_clears_files(tmp_path, monkeypatch):
    monkeypatch.setenv("BI_JOB_TTL_SECONDS", "-1")
    first = JobStore(str(tmp_path / "jobs.sqlite"))
    job = first.create(kind="manager", owner="user-a")
    first.complete(job.id, {"filename": "informe.html", "status": "success"})
    restarted = JobStore(str(tmp_path / "jobs.sqlite"))
    assert restarted.get(job.id, "user-a") is not None
    assert restarted.get(job.id, "user-b") is None
    assert restarted.file_allowed("informe.html", "user-a") is False
