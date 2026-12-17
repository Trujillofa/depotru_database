"""In-process background BI jobs. Sync report routes stay the default."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

Progress = Callable[[int, str], None]
JobFn = Callable[[Progress], dict[str, Any]]

_STATUSES = {"queued", "running", "succeeded", "failed", "expired", "cancelled"}


@dataclass
class Job:
    id: str
    kind: str
    owner: str
    status: str
    progress: int
    message: str
    result: dict[str, Any] | None
    error: str | None
    created_at: float
    updated_at: float

    def public(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "progress": self.progress,
            "message": self.message,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.status == "succeeded":
            payload["result"] = self.result
        return payload


class JobStore:
    def __init__(self, path: str) -> None:
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress INTEGER NOT NULL,
                    message TEXT NOT NULL,
                    result_json TEXT,
                    error TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS file_grants (
                    filename TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (filename, owner)
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def create(self, *, kind: str, owner: str) -> Job:
        now = time.time()
        job = Job(
            id=uuid.uuid4().hex,
            kind=kind,
            owner=owner,
            status="queued",
            progress=0,
            message="En cola",
            result=None,
            error=None,
            created_at=now,
            updated_at=now,
        )
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, kind, owner, status, progress, message,
                    result_json, error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)
                """,
                (
                    job.id,
                    job.kind,
                    job.owner,
                    job.status,
                    job.progress,
                    job.message,
                    job.created_at,
                    job.updated_at,
                ),
            )
        return job

    def get(self, job_id: str, owner: str) -> Job | None:
        self.expire_due()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None or row["owner"] != owner:
            return None
        return _row_to_job(row)

    def update(self, job_id: str, **fields: Any) -> None:
        allowed = {"status", "progress", "message", "error"}
        assignments = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "status" and value not in _STATUSES:
                continue
            assignments.append(f"{key} = ?")
            values.append(value)
        if not assignments:
            return
        assignments.append("updated_at = ?")
        values.append(time.time())
        values.append(job_id)
        with self._lock, self._connect() as conn:
            conn.execute(
                f"UPDATE jobs SET {', '.join(assignments)} WHERE id = ?",
                values,
            )

    def complete(self, job_id: str, result: dict[str, Any]) -> None:
        stored = dict(result)
        with self._lock, self._connect() as conn:
            owner_row = conn.execute(
                "SELECT owner FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            names: list[str] = []
            if owner_row is not None:
                owner = str(owner_row["owner"])
                artifact_id = stored.get("artifact_id")
                if isinstance(artifact_id, str) and artifact_id:
                    from business_analyzer.ai.bi_artifacts import assign_owner

                    if not assign_owner(artifact_id, owner):
                        stored.pop("download_url", None)
                        stored.pop("artifact_id", None)
                        stored.pop("filename", None)
                    else:
                        names = filenames_in(stored)
                else:
                    names = filenames_in(stored)
            conn.execute(
                """
                UPDATE jobs
                SET status = 'succeeded', progress = 100, message = 'Listo',
                    result_json = ?, error = NULL, updated_at = ?
                WHERE id = ? AND status != 'cancelled'
                """,
                (json.dumps(stored, default=str), time.time(), job_id),
            )
            if owner_row is not None and names:
                _grant_files(conn, str(owner_row["owner"]), names)

    def fail(self, job_id: str, message: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = 'failed', message = ?, error = ?, updated_at = ?
                WHERE id = ? AND status != 'cancelled'
                """,
                (message, message, time.time(), job_id),
            )

    def cancel(self, job_id: str, owner: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'cancelled', message = 'Cancelado', updated_at = ?
                WHERE id = ? AND owner = ? AND status = 'queued'
                """,
                (time.time(), job_id, owner),
            )
            return cur.rowcount == 1

    def expire_due(self) -> int:
        ttl = float(os.getenv("BI_JOB_TTL_SECONDS", "3600"))
        cutoff = time.time() - ttl
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'expired', result_json = NULL,
                    message = 'Expirado', updated_at = ?
                WHERE created_at < ?
                  AND status IN ('succeeded', 'failed', 'cancelled')
                """,
                (time.time(), cutoff),
            )
            conn.execute("DELETE FROM file_grants WHERE expires_at < ?", (time.time(),))
            removed = cur.rowcount
        from business_analyzer.ai.bi_artifacts import cleanup_expired

        cleanup_expired()
        return removed

    def grant_file(self, filename: str, owner: str) -> None:
        ttl = float(os.getenv("BI_JOB_TTL_SECONDS", "3600"))
        with self._lock, self._connect() as conn:
            _grant_files(conn, owner, [filename], ttl=ttl)

    def file_allowed(self, filename: str, owner: str) -> bool:
        self.expire_due()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM file_grants
                WHERE filename = ? AND owner = ? AND expires_at >= ?
                """,
                (filename, owner, time.time()),
            ).fetchone()
        return row is not None


def filenames_in(result: dict[str, Any]) -> list[str]:
    artifact_id = result.get("artifact_id")
    if isinstance(artifact_id, str) and artifact_id.strip():
        return [artifact_id.strip()]
    names: list[str] = []
    filename = result.get("filename")
    if isinstance(filename, str) and filename.strip():
        names.append(Path(filename).name)
    download = result.get("download_url")
    if isinstance(download, str) and download.strip():
        names.append(Path(download.split("?", 1)[0]).name)
    return [name for name in dict.fromkeys(names) if name not in {"", ".", ".."}]


def _grant_files(
    conn: sqlite3.Connection,
    owner: str,
    names: list[str],
    *,
    ttl: float | None = None,
) -> None:
    lifetime = float(os.getenv("BI_JOB_TTL_SECONDS", "3600") if ttl is None else ttl)
    expires = time.time() + lifetime
    for name in names:
        conn.execute(
            """
            INSERT INTO file_grants (filename, owner, expires_at)
            VALUES (?, ?, ?)
            ON CONFLICT(filename, owner) DO UPDATE SET expires_at = excluded.expires_at
            """,
            (name, owner, expires),
        )


def _row_to_job(row: sqlite3.Row) -> Job:
    result = None
    if row["result_json"] and row["status"] == "succeeded":
        try:
            parsed = json.loads(row["result_json"])
            result = parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError:
            result = None
    return Job(
        id=row["id"],
        kind=row["kind"],
        owner=row["owner"],
        status=row["status"],
        progress=row["progress"],
        message=row["message"],
        result=result,
        error=row["error"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class JobRunner:
    def __init__(self, store: JobStore, max_concurrent: int = 2) -> None:
        self.store = store
        self._sem = threading.Semaphore(max(1, max_concurrent))

    def submit(self, kind: str, owner: str, fn: JobFn) -> Job:
        self.store.expire_due()
        job = self.store.create(kind=kind, owner=owner)
        thread = threading.Thread(
            target=self._worker,
            args=(job.id, fn),
            name=f"bi-job-{job.id[:8]}",
            daemon=True,
        )
        thread.start()
        return job

    def _worker(self, job_id: str, fn: JobFn) -> None:
        self._sem.acquire()
        try:
            current = self._peek(job_id)
            if current is None or current.status == "cancelled":
                return
            self.store.update(
                job_id, status="running", progress=10, message="En progreso"
            )

            def progress(pct: int, message: str) -> None:
                bounded = max(0, min(99, int(pct)))
                self.store.update(job_id, progress=bounded, message=message[:180])

            call: Callable[[Progress], Any] = fn
            produced = call(progress)
            result = produced if isinstance(produced, dict) else {"value": produced}
            self.store.complete(job_id, result)
        except Exception:
            logger.exception("bi job failed")
            self.store.fail(job_id, "No se pudo generar el informe.")
        finally:
            self._sem.release()

    def _peek(self, job_id: str) -> Job | None:
        with self.store._lock, self.store._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        return _row_to_job(row)


_runner: JobRunner | None = None
_runner_lock = threading.Lock()


def get_job_runner() -> JobRunner:
    global _runner
    with _runner_lock:
        if _runner is None:
            path = os.getenv("BI_JOB_DB", "")
            if not path:
                from business_analyzer.core.config import Config

                root = Path(Config.OUTPUT_DIR)
                root.mkdir(parents=True, exist_ok=True)
                path = str(root / "bi_jobs.sqlite")
            limit = int(os.getenv("BI_JOB_CONCURRENCY", "2"))
            _runner = JobRunner(JobStore(path), max_concurrent=limit)
        return _runner


def reset_job_runner() -> None:
    global _runner
    with _runner_lock:
        _runner = None
