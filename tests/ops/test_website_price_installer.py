"""Regression tests for scripts/ops/install_website_price_timer.sh."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / "scripts" / "ops" / "install_website_price_timer.sh"
SERVICE_TPL = ROOT / "deploy" / "systemd" / "depotru-website-price.service"
TIMER_TPL = ROOT / "deploy" / "systemd" / "depotru-website-price.timer"


def _setup_fake_env(tmp_path: Path, *, host: str, user: str, uid: str = "1000"):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()

    def _write_exec(name: str, body: str) -> Path:
        p = fake_bin / name
        p.write_text(body, encoding="utf-8")
        p.chmod(0o755)
        return p

    _write_exec("uname", f"#!/bin/sh\necho {host}\n")
    _write_exec(
        "id",
        f'#!/bin/sh\nif [ "$1" = "-un" ]; then echo {user}; else echo {uid}; fi\n',
    )
    for tool in ("dirname", "mkdir", "install"):
        resolved = shutil.which(tool)
        assert resolved is not None
        (fake_bin / tool).symlink_to(resolved)

    systemctl_log = tmp_path / "systemctl.log"
    _write_exec(
        "systemctl",
        f'#!/bin/sh\necho "$@" >> "{systemctl_log}"\n',
    )
    docker_bin = _write_exec(
        "docker",
        '#!/bin/sh\nif [ "$1" = "image" ] && [ "$2" = "inspect" ]; then exit 0; fi\nexit 1\n',
    )

    repo = tmp_path / "repo"
    (repo / "scripts" / "ops").mkdir(parents=True)
    (repo / "deploy" / "systemd").mkdir(parents=True)
    script = repo / "scripts" / "ops" / "install_website_price_timer.sh"
    shutil.copy2(INSTALLER, script)
    shutil.copy2(SERVICE_TPL, repo / "deploy" / "systemd" / SERVICE_TPL.name)
    shutil.copy2(TIMER_TPL, repo / "deploy" / "systemd" / TIMER_TPL.name)

    magento_dir = tmp_path / "magento"
    magento_dir.mkdir()
    sync_env = tmp_path / "website-stock.env"
    sync_env.write_text("DUMMY=1\n", encoding="utf-8")
    home_dir = tmp_path / "home"
    home_dir.mkdir()

    env = {
        "PATH": str(fake_bin),
        "HOME": str(home_dir),
        "DEPOTRU_MAGENTO_DIR": str(magento_dir),
        "DEPOTRU_PRICE_SYNC_ENV": str(sync_env),
        "DEPOTRU_DOCKER_BIN": str(docker_bin),
    }
    return script, env, home_dir, systemctl_log


@pytest.mark.unit
@pytest.mark.parametrize(
    ("host", "user", "uid"),
    [
        ("archlinux2", "arch3", "1000"),
        ("omarchy", "yderf", "1000"),
        ("archlinux3", "root", "0"),
        ("archlinux3", "other", "1001"),
    ],
)
def test_price_installer_rejects_wrong_host_or_user(
    tmp_path, host: str, user: str, uid: str
):
    script, env, home_dir, systemctl_log = _setup_fake_env(
        tmp_path, host=host, user=user, uid=uid
    )
    result = subprocess.run(
        ["/usr/bin/bash", str(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 2
    assert f"{user}@{host}" in result.stderr
    assert "command not found" not in result.stderr
    assert not systemctl_log.exists()
    assert not (home_dir / ".config" / "systemd" / "user").exists()


@pytest.mark.unit
def test_price_installer_installs_paused_by_default(tmp_path):
    script, env, home_dir, systemctl_log = _setup_fake_env(
        tmp_path, host="archlinux3", user="arch3"
    )
    result = subprocess.run(
        ["/usr/bin/bash", str(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    unit_dir = home_dir / ".config" / "systemd" / "user"
    assert (unit_dir / "depotru-website-price.service").is_file()
    assert (unit_dir / "depotru-website-price.timer").is_file()
    calls = systemctl_log.read_text(encoding="utf-8").splitlines()
    assert calls == ["--user daemon-reload"]
    assert "paused state (not enabled)" in result.stdout


@pytest.mark.unit
def test_price_installer_enable_flag_activates_timer(tmp_path):
    script, env, _, systemctl_log = _setup_fake_env(
        tmp_path, host="archlinux3", user="arch3"
    )
    result = subprocess.run(
        ["/usr/bin/bash", str(script), "--enable"],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calls = systemctl_log.read_text(encoding="utf-8").splitlines()
    assert "--user daemon-reload" in calls
    assert "--user enable --now depotru-website-price.timer" in calls


@pytest.mark.unit
def test_price_installer_rejects_unknown_argument(tmp_path):
    script, env, _, systemctl_log = _setup_fake_env(
        tmp_path, host="archlinux3", user="arch3"
    )
    result = subprocess.run(
        ["/usr/bin/bash", str(script), "--bogus"],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 2
    assert "Unknown argument" in result.stderr
    assert not systemctl_log.exists()
