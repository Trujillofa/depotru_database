"""Atomic acceptance receipts. Successful evidence is not overwritten."""

from __future__ import annotations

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
    return {"schema": 2, "receipts": {}}


class Checkpoint:
    def __init__(self, path: Path, context: RunContext) -> None:
        self.path = path
        self.context = context
        self.document = self._load()

    def _load(self) -> dict[str, Any]:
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
        return data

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
        receipt = self.document["receipts"].get(self._key(question_id))
        if not isinstance(receipt, dict):
            return None
        if receipt.get("status") == "success" and self._compatible(receipt):
            return receipt
        return None

    def record(self, result: dict[str, Any]) -> None:
        question_id = str(result["id"])
        key = self._key(question_id)
        existing = self.document["receipts"].get(key)
        if (
            isinstance(existing, dict)
            and existing.get("status") == "success"
            and self._compatible(existing)
        ):
            return
        status = "success" if result.get("passed") is True else "failed"
        if result.get("difference_class") == "not_run":
            status = "unexecuted"
        self.document["receipts"][key] = {
            "surface": self.context.surface,
            "question_id": question_id,
            "status": status,
            "passed": bool(result.get("passed")),
            "difference_class": result.get("difference_class"),
            "dataset_fingerprint": self.context.dataset_fingerprint,
            "code_revision": self.context.code_revision,
            "reference_version": self.context.reference_version,
            "reporting_cutoff": self.context.reporting_cutoff,
        }
        self._write()

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(self.document, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(temporary, self.path)

    def pending(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Resume failed and unexecuted questions. Keep successful receipts."""
        chosen = []
        for item in items:
            if self.successful(str(item["id"])):
                continue
            chosen.append(item)
        return chosen
