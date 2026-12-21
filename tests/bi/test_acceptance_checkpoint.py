"""Resume follows the latest compatible attempt, not an older success."""

import json
import threading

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
    return [{"id": "q1", "category": "sales_history"}, {"id": "q2"}]


def _pass(qid: str = "q1") -> dict:
    return {
        "id": qid,
        "passed": True,
        "difference_class": "within_tolerance",
        "outcome": "supported",
        "comparison": "decimal_sum",
    }


def _fail(qid: str = "q1") -> dict:
    return {
        "id": qid,
        "passed": False,
        "difference_class": "mismatch",
        "outcome": "failed",
        "comparison": "decimal_sum",
        "failure_kind": "mismatch",
    }


def test_resume_skips_only_the_latest_compatible_success(tmp_path):
    store = Checkpoint(tmp_path / "engine.json", _context())
    store.record(_pass("q1"))
    store.record(_pass("q2"))
    assert store.pending(_items()) == []
    assert len(store.reused_results(_items())) == 2


def test_resume_after_partial_execution_repeats_only_the_failure(tmp_path):
    store = Checkpoint(tmp_path / "engine.json", _context())
    store.record(_pass("q1"))
    store.record(_fail("q2"))
    assert [item["id"] for item in store.pending(_items())] == ["q2"]
    assert store.successful("q1")["passed"] is True


def test_success_then_failure_invalidates_reuse(tmp_path):
    store = Checkpoint(tmp_path / "engine.json", _context())
    store.record(_pass())
    store.record(_fail())
    saved = json.loads((tmp_path / "engine.json").read_text(encoding="utf-8"))
    slot = saved["receipts"]["engine|q1"]
    assert slot["history"][0]["passed"] is True
    assert slot["latest"]["passed"] is False
    assert store.successful("q1") is None
    assert [item["id"] for item in store.pending([{"id": "q1"}])] == ["q1"]


def test_failure_then_success_can_be_reused(tmp_path):
    store = Checkpoint(tmp_path / "engine.json", _context())
    store.record(_fail())
    store.record(_pass())
    assert store.pending([{"id": "q1"}]) == []
    assert store.history("q1")[0]["passed"] is False


def test_context_changes_keep_history_and_do_not_reuse(tmp_path):
    path = tmp_path / "engine.json"
    Checkpoint(path, _context()).record(_pass())
    for override in (
        {"dataset_fingerprint": "dataset-b"},
        {"code_revision": "code-b"},
        {"reference_version": "sql-b"},
        {"reporting_cutoff": "2026-10-31"},
    ):
        changed = Checkpoint(path, _context(**override))
        assert changed.successful("q1") is None
        assert changed.history("q1")
        changed.record(_fail())
    original = Checkpoint(path, _context())
    assert original.history("q1")[0]["passed"] is True
    assert original.successful("q1")["dataset_fingerprint"] == "dataset-a"


def test_surfaces_do_not_share_receipts(tmp_path):
    engine = Checkpoint(tmp_path / "engine.json", _context("engine"))
    inbox = Checkpoint(tmp_path / "inbox.json", _context("inbox_http"))
    engine.record(_pass())
    assert inbox.pending([{"id": "q1"}]) == [{"id": "q1"}]


def test_interrupted_checkpoint_is_recovered_without_losing_the_file(tmp_path):
    path = tmp_path / "engine.json"
    path.write_text("{not-json", encoding="utf-8")
    store = Checkpoint(path, _context())
    assert store.pending(_items()) == _items()
    assert path.with_suffix(".json.corrupt").exists()


def test_concurrent_receipts_both_survive(tmp_path):
    path = tmp_path / "engine.json"
    barrier = threading.Barrier(2)

    def write(passed: bool) -> None:
        barrier.wait()
        Checkpoint(path, _context()).record(_pass() if passed else _fail())

    threads = [
        threading.Thread(target=write, args=(True,)),
        threading.Thread(target=write, args=(False,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    store = Checkpoint(path, _context())
    assert len(store.history("q1")) == 2
    assert store.history("q1")[0]["passed"] != store.history("q1")[1]["passed"]
