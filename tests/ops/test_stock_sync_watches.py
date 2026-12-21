"""Regression tests for stock-sync internal and external watchers."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SYNC_WATCH = ROOT / "scripts" / "ops" / "sync_watch.py"
EXTERNAL_WATCH = ROOT / "scripts" / "ops" / "sync_watch_external.py"
INSTALLER = ROOT / "scripts" / "ops" / "install_website_stock_timer.sh"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _entry(*, mode: str = "apply", ts: str | None = None, **extra) -> dict:
    data = {
        "ts": ts or datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "updated_skus": 1,
        "updated_items": 1,
        "errors": [],
        "reindex_status": 0,
        "cache_clean_status": 0,
    }
    data.update(extra)
    return data


def _write_log(path: Path, *entries: dict) -> None:
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")


@pytest.fixture
def internal_watch(tmp_path, monkeypatch):
    mod = _load(SYNC_WATCH, "sync_watch_under_test")
    monkeypatch.setattr(sys, "argv", ["sync_watch.py"])
    monkeypatch.setattr(mod, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(mod, "STOCK_LOG", tmp_path / "sync.log")
    return mod


@pytest.fixture
def external_watch(tmp_path, monkeypatch):
    mod = _load(EXTERNAL_WATCH, "sync_watch_external_under_test")
    monkeypatch.setattr(sys, "argv", ["sync_watch_external.py"])
    monkeypatch.setattr(mod, "STATE_FILE", tmp_path / "external_state.json")
    return mod


@pytest.mark.unit
def test_dry_run_does_not_look_healthy_or_clear_alert(internal_watch, tmp_path):
    mod = internal_watch
    _write_log(tmp_path / "sync.log", _entry(mode="dry-run"))
    mod.STATE_FILE.write_text(
        json.dumps(
            {
                "alert_active": True,
                "signature": "earlier",
                "last_sent_at": 1,
                "updated_at": "old",
            }
        ),
        encoding="utf-8",
    )
    calls: list[str] = []
    mod.send_telegram = lambda text: calls.append(text) or True

    assert mod.check() != []
    assert mod.main() == 0
    assert len(calls) == 1
    assert "cleared" not in calls[0]
    state = json.loads(mod.STATE_FILE.read_text(encoding="utf-8"))
    assert state["alert_active"] is True


@pytest.mark.unit
def test_last_real_apply_survives_following_dry_run(internal_watch, tmp_path):
    mod = internal_watch
    _write_log(
        tmp_path / "sync.log",
        _entry(mode="apply", ts=datetime.now(timezone.utc).isoformat()),
        _entry(mode="dry-run", ts=datetime.now(timezone.utc).isoformat()),
    )
    assert mod.check() == []


@pytest.mark.unit
def test_incomplete_log_entry_is_not_healthy(internal_watch, tmp_path):
    mod = internal_watch
    _write_log(
        tmp_path / "sync.log",
        {"ts": datetime.now(timezone.utc).isoformat()},
    )
    findings = mod.check()
    assert any("incomplete or invalid log entry" in f for f in findings)
    assert any("updated_skus" in f for f in findings)


@pytest.mark.unit
def test_truncated_or_non_object_log_entry_is_not_healthy(internal_watch, tmp_path):
    mod = internal_watch
    valid = json.dumps(_entry(mode="apply", ts=datetime.now(timezone.utc).isoformat()))
    dry_run = json.dumps(
        _entry(mode="dry-run", ts=datetime.now(timezone.utc).isoformat())
    )
    log_path = tmp_path / "sync.log"

    log_path.write_text(valid + '\n{"mode":\n', encoding="utf-8")
    findings = mod.check()
    assert any("malformed log entry at line 2" in f for f in findings)

    # A subsequent dry-run must not mask the corrupted entry.
    log_path.write_text(valid + '\n{"mode":\n' + dry_run + "\n", encoding="utf-8")
    findings = mod.check()
    assert any("malformed log entry at line 2" in f for f in findings)

    # Non-dict JSON is also rejected rather than falling back to an earlier entry.
    log_path.write_text(valid + "\n[1, 2]\n", encoding="utf-8")
    findings = mod.check()
    assert any("malformed log entry at line 2" in f for f in findings)

    # A later valid apply entry restores healthy status.
    log_path.write_text(valid + '\n{"mode":\n' + valid + "\n", encoding="utf-8")
    assert mod.check() == []


@pytest.mark.unit
def test_failed_alert_is_retried_and_only_success_rate_limits(internal_watch, tmp_path):
    mod = internal_watch
    _write_log(tmp_path / "sync.log", _entry(mode="dry-run"))
    result = {"ok": False}
    calls: list[str] = []

    def fake_send(text: str) -> bool:
        calls.append(text)
        return result["ok"]

    mod.send_telegram = fake_send

    assert mod.main() == 1
    state = json.loads(mod.STATE_FILE.read_text(encoding="utf-8"))
    assert state["alert_active"] is True
    assert "signature" not in state
    assert "last_sent_at" not in state

    assert mod.main() == 1
    assert len(calls) == 2

    result["ok"] = True
    assert mod.main() == 0
    assert len(calls) == 3
    state = json.loads(mod.STATE_FILE.read_text(encoding="utf-8"))
    assert state["alert_active"] is True
    assert "signature" in state
    assert "last_sent_at" in state

    assert mod.main() == 0
    assert len(calls) == 3


@pytest.mark.unit
def test_rate_limited_run_still_updates_heartbeat(internal_watch, tmp_path):
    mod = internal_watch
    _write_log(tmp_path / "sync.log", _entry(ts="2020-01-01T00:00:00+00:00"))
    clock = {"now": "2026-12-21T13:00:00+00:00"}
    mod.now_utc = lambda: clock["now"]
    calls: list[str] = []
    mod.send_telegram = lambda text: calls.append(text) or True

    assert mod.main() == 0
    first = json.loads(mod.STATE_FILE.read_text(encoding="utf-8"))
    assert first["updated_at"] == "2026-12-21T13:00:00+00:00"
    clock["now"] = "2026-12-21T13:30:00+00:00"
    assert mod.main() == 0
    second = json.loads(mod.STATE_FILE.read_text(encoding="utf-8"))
    assert len(calls) == 1
    assert second["updated_at"] == "2026-12-21T13:30:00+00:00"
    assert second["signature"] == first["signature"]


@pytest.mark.unit
def test_failed_recovery_alert_keeps_alert_active_and_retries(internal_watch, tmp_path):
    mod = internal_watch
    _write_log(tmp_path / "sync.log", _entry(mode="apply"))
    mod.STATE_FILE.write_text(
        json.dumps({"alert_active": True, "updated_at": "old"}), encoding="utf-8"
    )
    result = {"ok": False}
    calls: list[str] = []

    def fake_send(text: str) -> bool:
        calls.append(text)
        return result["ok"]

    mod.send_telegram = fake_send

    assert mod.main() == 1
    assert len(calls) == 1
    assert "cleared" in calls[0]
    state = json.loads(mod.STATE_FILE.read_text(encoding="utf-8"))
    assert state["alert_active"] is True

    result["ok"] = True
    assert mod.main() == 0
    assert len(calls) == 2
    state = json.loads(mod.STATE_FILE.read_text(encoding="utf-8"))
    assert state["alert_active"] is False


@pytest.mark.unit
def test_external_watch_checks_reachability_and_heartbeat(external_watch, monkeypatch):
    mod = external_watch
    state = {"value": (None, "ssh rc=255: Connection timed out")}
    monkeypatch.setattr(mod, "fetch_remote_state", lambda: state["value"])

    assert any("unreachable" in f for f in mod.check())

    fresh = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    state["value"] = ({"updated_at": fresh}, "")
    assert mod.check() == []

    stale = (datetime.now(timezone.utc) - timedelta(minutes=76)).isoformat()
    state["value"] = ({"updated_at": stale}, "")
    assert any("stale" in f for f in mod.check())

    state["value"] = ({"updated_at": "not-a-date"}, "")
    assert any("unreadable" in f for f in mod.check())


@pytest.mark.unit
def test_external_stale_alert_does_not_repeat_every_run(external_watch, monkeypatch):
    mod = external_watch
    current = {"dt": datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)}

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return current["dt"].replace(tzinfo=None)
            return current["dt"].astimezone(tz)

    monkeypatch.setattr(mod, "datetime", FakeDatetime)
    monkeypatch.setattr(
        mod,
        "time",
        SimpleNamespace(time=lambda: current["dt"].timestamp()),
    )
    monkeypatch.setattr(
        mod,
        "fetch_remote_state",
        lambda: ({"updated_at": "2026-12-20T00:00:00Z"}, ""),
    )
    calls: list[str] = []
    mod.send_telegram = lambda text: calls.append(text) or True

    assert mod.main() == 0
    assert len(calls) == 1
    first = json.loads(mod.STATE_FILE.read_text(encoding="utf-8"))

    current["dt"] += timedelta(minutes=30)
    assert mod.main() == 0
    assert len(calls) == 1
    second = json.loads(mod.STATE_FILE.read_text(encoding="utf-8"))
    assert second["signature"] == first["signature"]
    assert second["updated_at"] != first["updated_at"]

    current["dt"] += timedelta(hours=6)
    assert mod.main() == 0
    assert len(calls) == 2


@pytest.mark.unit
def test_external_failed_alert_retried_then_rate_limited(external_watch, monkeypatch):
    mod = external_watch
    monkeypatch.setattr(
        mod, "fetch_remote_state", lambda: (None, "ssh rc=255: timeout")
    )
    result = {"ok": False}
    calls: list[str] = []

    def fake_send(text: str) -> bool:
        calls.append(text)
        return result["ok"]

    mod.send_telegram = fake_send

    assert mod.main() == 1
    state = json.loads(mod.STATE_FILE.read_text(encoding="utf-8"))
    assert state["alert_active"] is True
    assert "signature" not in state
    assert "last_sent_at" not in state

    assert mod.main() == 1
    assert len(calls) == 2

    result["ok"] = True
    assert mod.main() == 0
    assert len(calls) == 3
    assert mod.main() == 0
    assert len(calls) == 3


@pytest.mark.unit
def test_external_watcher_supports_remote_environment_overrides(tmp_path, monkeypatch):
    overrides = {
        "DEPOTRU_WATCH_ENV_FILE": str(tmp_path / "alerts.env"),
        "DEPOTRU_WATCH_STATE_FILE": str(tmp_path / "state.json"),
        "DEPOTRU_WATCH_SSH_KEY": str(tmp_path / "key"),
        "DEPOTRU_WATCH_KNOWN_HOSTS": str(tmp_path / "known_hosts"),
        "DEPOTRU_WATCH_SSH_TARGET": "root@100.73.243.43",
        "DEPOTRU_WATCH_SSH_PORT": "2222",
    }
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)
    mod = _load(EXTERNAL_WATCH, "sync_watch_external_env_under_test")
    assert mod.ENV_FILE == tmp_path / "alerts.env"
    assert mod.STATE_FILE == tmp_path / "state.json"
    assert mod.SSH_KEY == str(tmp_path / "key")
    assert mod.SSH_KNOWN_HOSTS == str(tmp_path / "known_hosts")
    assert mod.SSH_TARGET == "root@100.73.243.43"
    assert mod.SSH_PORT == 2222


@pytest.mark.unit
def test_external_fetch_uses_exec_probe_and_rejects_empty_stdout(
    external_watch, monkeypatch
):
    mod = external_watch
    captured = {}

    class Result:
        returncode = 0
        stdout = '{"updated_at": "2026-12-21T13:30:00+00:00"}'
        stderr = ""

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return Result()

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    data, error = mod.fetch_remote_state()
    assert error == ""
    assert data == {"updated_at": "2026-12-21T13:30:00+00:00"}
    assert captured["args"][-1] == "probe"
    port_index = captured["args"].index("-p")
    assert captured["args"][port_index + 1] == "22"
    assert captured["kwargs"]["stdin"] == mod.subprocess.DEVNULL

    class EmptyResult(Result):
        stdout = ""

    monkeypatch.setattr(mod.subprocess, "run", lambda args, **kwargs: EmptyResult())
    data, error = mod.fetch_remote_state()
    assert data is None
    assert "invalid state JSON" in error


@pytest.mark.unit
def test_installer_does_not_require_hostname_command(tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    uname = fake_bin / "uname"
    uname.write_text("#!/bin/sh\necho test-host\n", encoding="utf-8")
    uname.chmod(0o755)
    dirname = shutil.which("dirname")
    assert dirname is not None
    (fake_bin / "dirname").symlink_to(dirname)

    repo = tmp_path / "repo"
    script_dir = repo / "scripts" / "ops"
    script_dir.mkdir(parents=True)
    script = script_dir / "install_website_stock_timer.sh"
    shutil.copy2(INSTALLER, script)

    env = {"PATH": str(fake_bin)}
    result = subprocess.run(
        ["/usr/bin/bash", str(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 2
    assert "host=test-host" in result.stderr
    assert "command not found" not in result.stderr
