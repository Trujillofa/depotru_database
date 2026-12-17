"""Immutable report copies. The friendly filename is not the authorization id."""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

_MANIFEST = "manifest.json"


def _root() -> Path:
    from business_analyzer.core.config import Config

    root = Path(Config.ensure_output_dir()).resolve() / "bi_artifacts"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _ttl() -> float:
    return float(os.getenv("BI_JOB_TTL_SECONDS", "3600"))


def publish_immutable_report(
    source: Path,
    *,
    report_type: str,
    owner: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    """Copy a finished report. Later writes to ``source`` do not change the copy."""
    artifact_id = uuid.uuid4().hex
    folder = _root() / artifact_id
    folder.mkdir(parents=True, exist_ok=False)
    friendly = source.name
    destination = folder / friendly
    shutil.copy2(source, destination)
    charts = source.parent / "charts"
    if charts.is_dir():
        shutil.copytree(charts, folder / "charts")
    stem = source.stem
    for extra in source.parent.glob(f"{stem}*"):
        if not extra.is_file() or extra.resolve() == source.resolve():
            continue
        shutil.copy2(extra, folder / extra.name)
    now = time.time()
    manifest = {
        "artifact_id": artifact_id,
        "owner": owner,
        "request_id": request_id,
        "report_type": report_type,
        "friendly_name": friendly,
        "storage_dir": str(folder),
        "created_at": now,
        "expires_at": now + _ttl(),
        "token": uuid.uuid4().hex,
    }
    (folder / _MANIFEST).write_text(
        json.dumps(manifest, sort_keys=True), encoding="utf-8"
    )
    return manifest


def _read_manifest(artifact_id: str) -> dict[str, Any] | None:
    if (
        not artifact_id
        or "/" in artifact_id
        or "\\" in artifact_id
        or ".." in artifact_id
    ):
        return None
    folder = _root() / artifact_id
    path = folder / _MANIFEST
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def assign_owner(artifact_id: str, owner: str) -> bool:
    manifest = _read_manifest(artifact_id)
    if manifest is None or not owner:
        return False
    current = manifest.get("owner")
    if current not in {None, "", owner}:
        return False
    manifest["owner"] = owner
    folder = Path(str(manifest["storage_dir"]))
    (folder / _MANIFEST).write_text(
        json.dumps(manifest, sort_keys=True), encoding="utf-8"
    )
    return True


def resolve_for_owner(artifact_id: str, owner: str) -> Path:
    manifest = _read_manifest(artifact_id)
    if manifest is None or manifest.get("owner") != owner:
        raise FileNotFoundError("report_not_found")
    if float(manifest.get("expires_at") or 0) < time.time():
        raise FileNotFoundError("report_expired")
    target = Path(str(manifest["storage_dir"])) / str(manifest["friendly_name"])
    if not target.is_file():
        raise FileNotFoundError("report_not_found")
    return target


def resolve_for_token(artifact_id: str, token: str) -> Path:
    manifest = _read_manifest(artifact_id)
    if manifest is None or not token or manifest.get("token") != token:
        raise FileNotFoundError("report_not_found")
    if float(manifest.get("expires_at") or 0) < time.time():
        raise FileNotFoundError("report_expired")
    target = Path(str(manifest["storage_dir"])) / str(manifest["friendly_name"])
    if not target.is_file():
        raise FileNotFoundError("report_not_found")
    return target


def friendly_name(artifact_id: str) -> str:
    manifest = _read_manifest(artifact_id)
    if manifest is None:
        return "informe"
    name = manifest.get("friendly_name")
    return str(name) if isinstance(name, str) and name else "informe"


def cleanup_expired() -> int:
    """Delete only expired artifact directories. Leave unrelated reports alone."""
    removed = 0
    root = _root()
    now = time.time()
    for folder in root.iterdir():
        if not folder.is_dir():
            continue
        manifest_path = folder / _MANIFEST
        if not manifest_path.is_file():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        expires = float(data.get("expires_at") or 0) if isinstance(data, dict) else 0
        if expires and expires < now:
            shutil.rmtree(folder)
            removed += 1
    return removed
