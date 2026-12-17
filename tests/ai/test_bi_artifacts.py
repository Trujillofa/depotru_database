"""Immutable report copies stay owned and are cleaned up only when expired."""

from pathlib import Path

from business_analyzer.ai.bi_artifacts import (
    cleanup_expired,
    publish_immutable_report,
    resolve_for_token,
)


def test_regeneration_does_not_replace_the_first_artifact(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("BI_JOB_TTL_SECONDS", "3600")
    source = tmp_path / "informe.html"
    source.write_text("primero", encoding="utf-8")
    first = publish_immutable_report(
        source, report_type="manager", owner="a", request_id="1"
    )
    source.write_text("despues", encoding="utf-8")
    second = publish_immutable_report(
        source, report_type="manager", owner="b", request_id="2"
    )
    assert first["artifact_id"] != second["artifact_id"]
    assert (
        resolve_for_token(first["artifact_id"], first["token"]).read_text(
            encoding="utf-8"
        )
        == "primero"
    )
    assert (
        resolve_for_token(second["artifact_id"], second["token"]).read_text(
            encoding="utf-8"
        )
        == "despues"
    )


def test_cleanup_removes_expired_artifacts_only(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("BI_JOB_TTL_SECONDS", "-1")
    source = tmp_path / "informe.html"
    source.write_text("viejo", encoding="utf-8")
    publish_immutable_report(source, report_type="manager", owner="a", request_id="1")
    unrelated = tmp_path / "otro.html"
    unrelated.write_text("conservar", encoding="utf-8")
    assert cleanup_expired() == 1
    assert list((tmp_path / "bi_artifacts").glob("*")) == []
    assert unrelated.read_text(encoding="utf-8") == "conservar"
    assert Path(source).is_file()
