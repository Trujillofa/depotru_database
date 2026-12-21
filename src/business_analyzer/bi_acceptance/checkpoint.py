"""Atomic acceptance receipts.

Historical attempts are append-only. Resume follows the latest attempt for
the same evaluation context, so a newer failure is not hidden by an older pass.
"""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RunContext:
    surface: str
    dataset_fingerprint: str
    code_revision: str
    reference_version: str
    reporting_cutoff: str


def _empty() -> dict[str, Any]:
    return {"schema": 3, "receipts": {}}


class Checkpoint:
    def __init__(self, path: Path, context: RunContext) -> None:
        self.path = path
        self.context = context
        self.document = self._load_file()

    def _lock_path(self) -> Path:
        return self.path.with_suffix(self.path.suffix + ".lock")

    def _exclusive(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self._lock_path().open("a", encoding="utf-8")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        return handle

    def _load_file(self) -> dict[str, Any]:
        if not self.path.exists():
            return _empty()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            broken = self.path.with_suffix(self.path.suffix + ".corrupt")
            self.path.replace(broken)
            return _empty()
        if not isinstance(data, dict) or not isinstance(data.get("receipts"), dict):
            return _empty()
        receipts: dict[str, Any] = {}
        for key, slot in data["receipts"].items():
            receipts[str(key)] = _normalize_slot(slot)
        return {"schema": 3, "receipts": receipts}

    def _key(self, question_id: str) -> str:
        return f"{self.context.surface}|{question_id}"

    def _compatible(self, receipt: dict[str, Any]) -> bool:
        return (
            receipt.get("surface") == self.context.surface
            and receipt.get("dataset_fingerprint") == self.context.dataset_fingerprint
            and receipt.get("code_revision") == self.context.code_revision
            and receipt.get("reference_version") == self.context.reference_version
            and receipt.get("reporting_cutoff") == self.context.reporting_cutoff
        )

    def successful(self, question_id: str) -> dict[str, Any] | None:
        """Reuse only when the newest attempt for this context succeeded."""
        for attempt in reversed(self.history(question_id)):
            if not self._compatible(attempt):
                continue
            if attempt.get("status") == "success":
                return attempt
            return None
        return None

    def history(self, question_id: str) -> list[dict[str, Any]]:
        slot = self.document["receipts"].get(self._key(question_id))
        if not isinstance(slot, dict):
            return []
        history = slot.get("history")
        if not isinstance(history, list):
            return []
        return [dict(item) for item in history if isinstance(item, dict)]

    def record(self, result: dict[str, Any]) -> None:
        """Append one attempt. A later failure becomes the latest attempt."""
        attempt = _attempt(result, self.context)
        with self._exclusive() as handle:
            try:
                self.document = self._load_file()
                key = self._key(str(result["id"]))
                slot = self.document["receipts"].get(key)
                if not isinstance(slot, dict):
                    slot = {"history": [], "latest": None}
                history = slot.get("history")
                if not isinstance(history, list):
                    history = []
                history.append(attempt)
                slot["history"] = history
                slot["latest"] = dict(attempt)
                self.document["receipts"][key] = slot
                self._write_atomic()
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _write_atomic(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(self.document, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(temporary, self.path)

    def pending(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Retry failed and unexecuted questions. Reuse only the latest success."""
        chosen = []
        for item in items:
            if self.successful(str(item["id"])):
                continue
            chosen.append(item)
        return chosen

    def reused_results(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        reused = []
        for item in items:
            receipt = self.successful(str(item["id"]))
            if receipt is None:
                continue
            reused.append(_result_from_receipt(receipt, item))
        return reused


def _status_of(result: dict[str, Any]) -> str:
    if result.get("difference_class") == "not_run":
        return "unexecuted"
    if result.get("passed") is True:
        return "success"
    return "failed"


def _attempt(result: dict[str, Any], context: RunContext) -> dict[str, Any]:
    """Sanitized diagnostics. Raw rows and amounts are not stored."""
    failure = result.get("failure_kind")
    return {
        "surface": context.surface,
        "question_id": str(result["id"]),
        "status": _status_of(result),
        "passed": bool(result.get("passed")),
        "difference_class": result.get("difference_class"),
        "outcome": result.get("outcome"),
        "comparison": result.get("comparison"),
        "category": result.get("category"),
        "failure_kind": failure if isinstance(failure, str) else None,
        "provider_failure": (
            result.get("provider_failure")
            if isinstance(result.get("provider_failure"), str)
            else None
        ),
        "dataset_fingerprint": context.dataset_fingerprint,
        "code_revision": context.code_revision,
        "reference_version": context.reference_version,
        "reporting_cutoff": context.reporting_cutoff,
    }


def _result_from_receipt(
    receipt: dict[str, Any], item: dict[str, Any]
) -> dict[str, Any]:
    return {
        "id": item["id"],
        "category": item.get("category") or receipt.get("category"),
        "surface": receipt.get("surface"),
        "passed": bool(receipt.get("passed")),
        "comparison": item.get("comparison") or receipt.get("comparison"),
        "difference_class": receipt.get("difference_class"),
        "outcome": receipt.get("outcome")
        or ("supported" if receipt.get("passed") else "failed"),
        "failure_kind": receipt.get("failure_kind"),
        "provider_failure": receipt.get("provider_failure"),
        "reused": True,
    }


def _normalize_slot(slot: Any) -> dict[str, Any]:
    if isinstance(slot, dict) and isinstance(slot.get("history"), list):
        return slot
    if isinstance(slot, dict) and "status" in slot:
        attempt = dict(slot)
        return {"history": [attempt], "latest": attempt}
    return {"history": [], "latest": None}
