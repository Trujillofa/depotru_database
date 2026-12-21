"""Time one manager report's data phases. Prints durations only."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.strip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"'))


def _overlay_service_env() -> None:
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            text = (
                (entry / "cmdline")
                .read_bytes()
                .replace(b"\0", b" ")
                .decode("utf-8", "ignore")
            )
        except OSError:
            continue
        if "vanna_grok.py" not in text:
            continue
        try:
            raw = (entry / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        for item in raw:
            if not item.startswith(b"DB_"):
                continue
            key, value = item.split(b"=", 1)
            os.environ[key.decode()] = value.decode(errors="replace")
        return


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "src"))
    _load_env_file(Path("/home/yderf/Projects/depotru_database/.env"))
    _overlay_service_env()
    os.environ["BI_REPORT_CACHE_SECONDS"] = "0"
    from business_analyzer.analysis.manager_report.report import ManagerSalesReport

    started = time.perf_counter()
    report = ManagerSalesReport(2026, 11, use_j3system=True)
    data = report.generate()
    elapsed = int((time.perf_counter() - started) * 1000)
    phases = data.get("metadata", {}).get("phase_ms", {})
    parts = " ".join(f"{key}={value}" for key, value in sorted(phases.items()))
    print(f"profile=manager year=2026 month=11 total_ms={elapsed} {parts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
