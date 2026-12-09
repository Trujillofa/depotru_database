"""One dependency source: pyproject.toml + uv.lock (issue #140).

The retired files were compatibility shims that could silently drift from
``pyproject.toml``; the Containerfile used to install one of them instead of the
project itself.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

RETIRED_SHIMS = ("requirements.txt", "setup.py", "environment.yml")


def test_retired_dependency_shims_stay_deleted() -> None:
    present = [name for name in RETIRED_SHIMS if (ROOT / name).exists()]
    assert present == [], f"dependency shim(s) reintroduced: {present}"


def test_containerfile_installs_the_project() -> None:
    containerfile = (ROOT / "Containerfile").read_text(encoding="utf-8")
    assert "-r requirements.txt" not in containerfile
    assert "pip install --no-cache-dir -e ." in containerfile
