"""Resume reuses only compatible successful receipts."""

import json

from business_analyzer.bi_acceptance.checkpoint import Checkpoint, RunContext


def _context(surface: str = "engine", **overrides) -> RunContext:
    values = {
        "surface": surface,
        "dataset_fingerprint": "dataset-a",
        "code_revision": "code-a",
        "reference_version": "sql-a",
        "reporting_cutoff": "2026-11-30",
    }
    values.update(overrides)
    return RunContext(**values)


def _items():
    return [{"id": "q1"}, {"id": "q2"}]


def test_resume_skips_a_completed_compatible_success(tmp_path):
    path = tmp_path / "engine.json"
    store = Checkpoint(path, _context())
    calls = []

    def remember(result):
        calls.append(result["id"])
        store.record(result)

    store.record({"id": "q1", "passed": True, "difference_class": "within_tolerance"})
    store.record({"id": "q2", "passed": True, "difference_class": "within_tolerance"})
    assert store.pending(_items()) == []
    assert calls == []


def test_resume_after_partial_execution_repeats_only_the_failure(tmp_path):
    store = Checkpoint(tmp_path / "engine.json", _context())
    store.record({"id": "q1", "passed": True, "difference_class": "within_tolerance"})
    store.record({"id": "q2", "passed": False, "difference_class": "mismatch"})
    assert [item["id"] for item in store.pending(_items())] == ["q2"]
    assert store.successful("q1")["passed"] is True


def test_interrupted_checkpoint_is_recovered_without_losing_the_file(tmp_path):
    path = tmp_path / "engine.json"
    path.write_text("{not-json", encoding="utf-8")
    store = Checkpoint(path, _context())
    assert store.pending(_items()) == _items()
    assert path.with_suffix(".json.corrupt").exists()


def test_surfaces_and_context_changes_do_not_reuse_receipts(tmp_path):
    engine = Checkpoint(tmp_path / "engine.json", _context("engine"))
    inbox = Checkpoint(tmp_path / "inbox.json", _context("inbox_http"))
    engine.record({"id": "q1", "passed": True, "difference_class": "within_tolerance"})
    assert inbox.pending([{"id": "q1"}]) == [{"id": "q1"}]
    changed = Checkpoint(
        tmp_path / "engine.json", _context(dataset_fingerprint="dataset-b")
    )
    assert changed.successful("q1") is None
    changed_sql = Checkpoint(
        tmp_path / "engine.json", _context(reference_version="sql-b")
    )
    assert [item["id"] for item in changed_sql.pending([{"id": "q1"}])] == ["q1"]


def test_a_later_failure_does_not_erase_success(tmp_path):
    store = Checkpoint(tmp_path / "engine.json", _context())
    store.record({"id": "q1", "passed": True, "difference_class": "within_tolerance"})
    store.record({"id": "q1", "passed": False, "difference_class": "mismatch"})
    saved = json.loads((tmp_path / "engine.json").read_text(encoding="utf-8"))
    assert saved["receipts"]["engine|q1"]["passed"] is True
