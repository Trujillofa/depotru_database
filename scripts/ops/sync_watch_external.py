#!/usr/bin/env python3
"""External dead-man watcher for the Depotru stock sync on archlinux2.

Runs on archlinux3 as root via systemd timer. Reads archlinux2's watcher
heartbeat over restricted SSH and sends a Telegram alert when archlinux2 is
unreachable or its watcher stops updating its state.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ENV_FILE = Path(
    os.environ.get("DEPOTRU_WATCH_ENV_FILE", "/opt/stacks/depotru/env/inbox.env")
)
STATE_FILE = Path(
    os.environ.get(
        "DEPOTRU_WATCH_STATE_FILE",
        "/opt/stacks/depotru/security/sync_watch_external_state.json",
    )
)
SSH_BIN = "/usr/bin/ssh"
SSH_KEY = os.environ.get("DEPOTRU_WATCH_SSH_KEY", "/root/.ssh/depotru-external-watch")
SSH_KNOWN_HOSTS = os.environ.get("DEPOTRU_WATCH_KNOWN_HOSTS", "/root/.ssh/known_hosts")
# Default to the LAN IPv4 address so the connection reaches archlinux2's
# OpenSSH sshd and enforces the authorized_keys forced command. Tailscale SSH
# ignores that restriction and hostname resolution can intermittently select it.
# Remote watchers (e.g. trujillo-server) override this with archlinux2's
# Tailscale IPv4 address via DEPOTRU_WATCH_SSH_TARGET.
SSH_TARGET = os.environ.get("DEPOTRU_WATCH_SSH_TARGET", "root@192.168.0.155")
SSH_PORT = int(os.environ.get("DEPOTRU_WATCH_SSH_PORT", "22"))
HEARTBEAT_MAX_AGE = timedelta(minutes=75)
RATE_LIMIT_SECONDS = 6 * 3600


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def send_telegram(text: str) -> bool:
    env = load_env_file(ENV_FILE)
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = env.get("TELEGRAM_CHAT_ID", "")
    if not chat_id:
        ids = [
            x.strip()
            for x in env.get("TELEGRAM_ALLOWED_CHAT_IDS", "").split(",")
            if x.strip()
        ]
        chat_id = ids[0] if len(ids) == 1 else ""
    if not token or not chat_id:
        print(f"{now_utc()} ERROR Telegram config missing/ambiguous", flush=True)
        return False
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data, method="POST"
    )
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            result = json.loads(resp.read().decode())
            return bool(result.get("ok"))
    except Exception as exc:  # noqa: BLE001
        print(f"{now_utc()} ERROR Telegram send failed: {exc}", flush=True)
        return False


def fetch_remote_state() -> tuple[dict | None, str]:
    args = [
        SSH_BIN,
        "-i",
        SSH_KEY,
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-p",
        str(SSH_PORT),
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={SSH_KNOWN_HOSTS}",
        SSH_TARGET,
        # The authorized key runs a forced `cat` command. Send a harmless exec
        # request so ssh does not open a shell/pty session that can race EOF
        # and return rc=0 with empty stdout.
        "probe",
    ]
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except Exception as exc:  # noqa: BLE001
        return None, f"ssh failed: {exc}"
    if proc.returncode != 0:
        error_lines = [
            line.strip()
            for line in (proc.stderr or proc.stdout or "").splitlines()
            if line.strip()
        ]
        detail = error_lines[-1][:200] if error_lines else "no output"
        return None, f"ssh rc={proc.returncode}: {detail}"
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return None, f"invalid state JSON: {exc}"
    if not isinstance(data, dict):
        return None, "remote state is not a JSON object"
    return data, ""


def check() -> list[str]:
    data, error = fetch_remote_state()
    if data is None:
        return [f"EXTERNAL: archlinux2 stock watcher unreachable ({error})"]
    ts_raw = str(data.get("updated_at") or "")
    try:
        heartbeat = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        if heartbeat.tzinfo is None:
            heartbeat = heartbeat.replace(tzinfo=timezone.utc)
    except ValueError:
        return [
            "EXTERNAL: archlinux2 watcher state has unreadable "
            f"updated_at={ts_raw!r}"
        ]
    age = datetime.now(timezone.utc) - heartbeat.astimezone(timezone.utc)
    if age > HEARTBEAT_MAX_AGE:
        return [
            "EXTERNAL: archlinux2 watcher heartbeat stale: "
            f"updated_at={ts_raw} age={int(age.total_seconds())}s"
        ]
    return []


def alert_signature(findings: list[str]) -> str:
    """Hash a stable failure category, not volatile message details."""
    normalized: list[str] = []
    for finding in findings:
        if finding.startswith("EXTERNAL: archlinux2 stock watcher unreachable"):
            normalized.append("archlinux2-unreachable")
        elif finding.startswith("EXTERNAL: archlinux2 watcher heartbeat stale"):
            normalized.append("archlinux2-heartbeat-stale")
        elif finding.startswith("EXTERNAL: archlinux2 watcher state has unreadable"):
            normalized.append("archlinux2-state-unreadable")
        else:
            normalized.append(finding)
    return hashlib.sha256("\n".join(normalized).encode()).hexdigest()


def save_state(data: dict) -> None:
    STATE_FILE.write_text(json.dumps(data), encoding="utf-8")
    os.chmod(STATE_FILE, 0o600)


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        ok = send_telegram(
            "Depotru external stock-watch test: alert channel is configured."
        )
        print(f"{now_utc()} Telegram test {'sent' if ok else 'FAILED'}", flush=True)
        return 0 if ok else 1
    STATE_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE_FILE.parent.chmod(0o700)
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        state = {}
    findings = check()
    if not findings:
        if state.get("alert_active"):
            ok = send_telegram(
                "Depotru external stock-watch alert cleared: "
                "archlinux2 watcher is reachable and heartbeating."
            )
            if not ok:
                save_state({"alert_active": True, "updated_at": now_utc()})
                print(
                    f"{now_utc()} OK archlinux2 watcher healthy; "
                    "recovery alert FAILED",
                    flush=True,
                )
                return 1
            print(f"{now_utc()} recovery alert sent", flush=True)
        save_state({"alert_active": False, "updated_at": now_utc()})
        print(f"{now_utc()} OK archlinux2 watcher healthy", flush=True)
        return 0
    digest = alert_signature(findings)
    last_sent = float(state.get("last_sent_at") or 0)
    if (
        state.get("signature") == digest
        and (time.time() - last_sent) < RATE_LIMIT_SECONDS
    ):
        save_state(
            {
                "alert_active": True,
                "signature": state.get("signature"),
                "last_sent_at": last_sent,
                "updated_at": now_utc(),
            }
        )
        print(f"{now_utc()} findings={len(findings)} alert rate-limited", flush=True)
        return 0
    text = (
        "Depotru external stock-watch alert at "
        + now_utc()
        + ":\n"
        + "\n".join(findings)
    )
    ok = send_telegram(text)
    new_state: dict = {"alert_active": True, "updated_at": now_utc()}
    if ok:
        new_state["signature"] = digest
        new_state["last_sent_at"] = time.time()
    elif state.get("signature") == digest and state.get("last_sent_at"):
        # Preserve the previous successful-send marker so a failed delivery is
        # retried on the next run, but do not reset an existing rate limit.
        new_state["signature"] = state["signature"]
        new_state["last_sent_at"] = state["last_sent_at"]
    save_state(new_state)
    print(
        f"{now_utc()} findings={len(findings)} alert={'sent' if ok else 'FAILED'}",
        flush=True,
    )
    for line in findings:
        print("  " + line, flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
