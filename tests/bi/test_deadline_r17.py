"""The shared deadline and the leftover-worker cap are enforced together."""

import threading
import time

from business_analyzer.bi_acceptance.runner import run_question
from business_analyzer.bi_acceptance.surfaces import _MAX_ORPHANS, _SLOTS, _limit
from tests.bi.test_deadline_r11 import _wait_idle


def test_a_slow_reference_cannot_pass_after_the_deadline():
    _wait_idle()

    def ask(_question):
        return {"ok": True, "rows": [{"valor": 1}]}

    def query(_sql):
        time.sleep(0.2)
        return [{"valor": 1}]

    item = {
        "id": "q-deadline",
        "category": "sales_history",
        "comparison": "decimal_sum",
        "question": "uno",
        "execute_reference": True,
        "reference_sql": "SELECT 1 AS valor",
        "timeout_s": 0.05,
    }
    started = time.monotonic()
    result = run_question(item, query=query, ask=ask, surface="engine")
    elapsed = time.monotonic() - started
    assert result["passed"] is False
    assert result["difference_class"] == "timeout"
    assert elapsed < 0.12
    time.sleep(0.25)
    assert result["passed"] is False
    assert result["difference_class"] == "timeout"


def test_four_simultaneous_timeouts_cannot_exceed_the_leftover_cap():
    _wait_idle()
    barrier = threading.Barrier(4)
    results = []
    lock = threading.Lock()

    def slow():
        time.sleep(0.25)
        return {"ok": True}

    def caller():
        barrier.wait(timeout=2)
        result = _limit(slow, 0.05)
        with lock:
            results.append(result)

    threads = [threading.Thread(target=caller) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    alive = [
        thread
        for thread in threading.enumerate()
        if thread.name == "bi-accept" and thread.is_alive()
    ]
    assert len(results) == 4
    assert all(
        item["failure_kind"] == "timeout" and item["ok"] is False for item in results
    )
    assert len(alive) <= _MAX_ORPHANS
    assert len(alive) == _MAX_ORPHANS


def test_work_recovers_after_the_outstanding_workers_finish():
    _wait_idle()
    result = _limit(lambda: {"ok": True, "rows": []}, 1)
    assert result["ok"] is True
    assert result.get("failure_kind") is None


def test_semaphore_wait_is_inside_the_deadline():
    _wait_idle()
    held = 0
    try:
        while held < 4 and _SLOTS.acquire(timeout=0.05):
            held += 1
        started = time.monotonic()
        result = _limit(lambda: {"ok": True}, 0.05)
        elapsed = time.monotonic() - started
    finally:
        for _ in range(held):
            _SLOTS.release()
    assert result["failure_kind"] == "timeout"
    assert result["ok"] is False
    assert elapsed < 0.15
    _wait_idle()
