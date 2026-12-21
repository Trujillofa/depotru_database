#!/usr/bin/env python3
"""Alert when Depotru stock sync fails or misses its scheduled run.

Runs on archlinux2 as root via systemd timer. Sends Telegram using
/opt/stacks/depotru/alerts.env (root-only, Telegram alert credentials).
Stock schedule is America/Bogota (UTC-5, no DST).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ENV_FILE = Path("/opt/stacks/depotru/alerts.env")
STATE_FILE = Path("/opt/stacks/depotru/security/sync_watch_state.json")
STOCK_LOG = Path(
    "/opt/stacks/depotru/website-sync/reports/website_stock_allowlist_sync.log"
)
BOGOTA = ZoneInfo("America/Bogota")
SLOTS = [(7, 15), (9, 15), (11, 15), (13, 15), (15, 15), (17, 15), (21, 30)]
GRACE = timedelta(minutes=20)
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


def latest_slot_bogota(now_bogota: datetime) -> datetime:
    candidates = []
    for day_offset in (0, -1):
        day = (now_bogota + timedelta(days=day_offset)).date()
        for hour, minute in SLOTS:
            slot = datetime(day.year, day.month, day.day, hour, minute, tzinfo=BOGOTA)
            candidates.append(slot)
    eligible = [s for s in candidates if s <= now_bogota - GRACE]
    return max(eligible) if eligible else now_bogota - timedelta(hours=1)


def last_log_entry() -> dict | None:
    if not STOCK_LOG.is_file():
        return None
    last: dict | None = None
    with STOCK_LOG.open("r", encoding="utf-8", errors="replace") as fh:
        for line_no, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError as exc:
                last = {"_malformed_line": line_no, "_malformed_error": exc.msg}
                continue
            if not isinstance(entry, dict):
                last = {
                    "_malformed_line": line_no,
                    "_malformed_error": f"expected JSON object, got {type(entry).__name__}",
                }
                continue
            if entry.get("mode") != "dry-run":
                last = entry
    return last


def validate_apply_entry(entry: dict) -> list[str]:
    issues: list[str] = []
    if entry.get("mode") != "apply":
        issues.append(f"mode={entry.get('mode')!r}")
    for key in ("updated_skus", "updated_items"):
        val = entry.get(key)
        if not isinstance(val, int) or isinstance(val, bool) or val < 0:
            issues.append(f"{key}={val!r}")
    if not isinstance(entry.get("errors"), list):
        issues.append(f"errors={entry.get('errors')!r}")
    for key in ("reindex_status", "cache_clean_status"):
        val = entry.get(key)
        if not isinstance(val, int) or isinstance(val, bool):
            issues.append(f"{key}={val!r}")
    return issues


def check() -> list[str]:
    findings: list[str] = []
    entry = last_log_entry()
    if not entry:
        return ["STOCK SYNC: no readable real stock sync log entry on archlinux2"]
    if "_malformed_line" in entry:
        return [
            f"STOCK SYNC FAILED: malformed log entry at line {entry['_malformed_line']}: "
            f"{entry['_malformed_error']}"
        ]
    ts_raw = str(entry.get("ts") or "")
    last_ts: datetime | None
    try:
        last_ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        if last_ts.tzinfo is None:
            last_ts = last_ts.replace(tzinfo=timezone.utc)
    except ValueError:
        last_ts = None
        findings.append(f"STOCK SYNC: unreadable last timestamp {ts_raw!r}")
    issues = validate_apply_entry(entry)
    if issues:
        findings.append(
            f"STOCK SYNC FAILED: incomplete or invalid log entry at {ts_raw}: "
            + ", ".join(issues)
        )
    errors = entry.get("errors")
    if isinstance(errors, list) and errors:
        findings.append(
            f"STOCK SYNC FAILED: errors={json.dumps(errors)[:300]} at {ts_raw}"
        )
    for key in ("reindex_status", "cache_clean_status"):
        val = entry.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val != 0:
            findings.append(f"STOCK SYNC: {key}={val} at {ts_raw}")
    if last_ts is None:
        return findings
    now_b = datetime.now(BOGOTA)
    slot = latest_slot_bogota(now_b)
    if last_ts < (slot - timedelta(minutes=15)).astimezone(timezone.utc):
        findings.append(
            "STOCK SYNC STALE: last entry is older than the latest due " "scheduled run"
        )
    return findings


def save_state(data: dict) -> None:
    STATE_FILE.write_text(json.dumps(data), encoding="utf-8")
    os.chmod(STATE_FILE, 0o600)


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        ok = send_telegram(
            "Depotru stock-sync watcher test: alert channel is configured."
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
                "Depotru stock sync alert cleared: latest stock sync is healthy."
            )
            if not ok:
                save_state({"alert_active": True, "updated_at": now_utc()})
                print(
                    f"{now_utc()} OK stock sync healthy; recovery alert FAILED",
                    flush=True,
                )
                return 1
            print(f"{now_utc()} recovery alert sent", flush=True)
        save_state({"alert_active": False, "updated_at": now_utc()})
        print(f"{now_utc()} OK stock sync healthy", flush=True)
        return 0
    digest = hashlib.sha256("\n".join(findings).encode()).hexdigest()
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
    text = "Depotru sync alert at " + now_utc() + ":\n" + "\n".join(findings)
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
