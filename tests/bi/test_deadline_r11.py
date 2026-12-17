"""Timed-out acceptance work stays bounded and cannot rewrite a receipt."""

import threading
import time
import urllib.error
import urllib.request

from business_analyzer.ai.bi_deadline import overall_deadline, remaining_seconds
from business_analyzer.bi_acceptance.runner import run_question
from business_analyzer.bi_acceptance.surfaces import (
    _MAX_ORPHANS,
    _limit,
    bff_http_ask,
    engine_ask,
)


def _wait_idle() -> None:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        alive = [
            thread
            for thread in threading.enumerate()
            if thread.name == "bi-accept" and thread.is_alive()
        ]
        if not alive:
            return
        time.sleep(0.02)


def test_repeated_timeouts_do_not_accumulate_workers():
    _wait_idle()

    def slow():
        time.sleep(0.4)
        return {"ok": True}

    for _ in range(6):
        result = _limit(slow, 0.01)
        assert result["failure_kind"] == "timeout"
        assert result["ok"] is False
    alive = [
        thread
        for thread in threading.enumerate()
        if thread.name == "bi-accept" and thread.is_alive()
    ]
    assert len(alive) <= _MAX_ORPHANS


def test_a_late_worker_cannot_replace_the_timeout_receipt():
    _wait_idle()
    receipt = {"status": "timeout"}

    def slow():
        time.sleep(0.15)
        receipt["status"] = "late"
        return {"ok": True, "rows": [{"valor": 1}]}

    result = _limit(slow, 0.01)
    assert result["failure_kind"] == "timeout"
    time.sleep(0.25)
    assert receipt["status"] == "late"
    assert result == {
        "ok": False,
        "failure_kind": "timeout",
        "error": "Tiempo agotado.",
    }


def test_engine_ask_uses_the_shared_deadline(monkeypatch):
    _wait_idle()

    def hang(question, **_kwargs):
        del question
        time.sleep(0.4)
        return {"ok": True}

    monkeypatch.setattr("business_analyzer.ai.bi_api.ask_nl", hang)
    started = time.monotonic()
    with overall_deadline(0.05):
        result = engine_ask("total", timeout_s=30)
    assert result["failure_kind"] == "timeout"
    assert time.monotonic() - started < 0.2


def test_bff_http_timeout_is_the_time_remaining(monkeypatch):
    _wait_idle()
    seen = []

    def fake_urlopen(_request, timeout):
        seen.append(timeout)
        raise urllib.error.URLError("down")

    monkeypatch.setenv("BI_BENCH_BFF_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("BI_BENCH_API_KEY", "bikey")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with overall_deadline(0.2):
        time.sleep(0.05)
        result = bff_http_ask("total", timeout_s=30)
    assert result["failure_kind"] == "unexecuted"
    assert seen
    assert seen[0] <= 0.2


def test_reference_sql_sees_the_same_deadline():
    observed = {}

    def ask(_question):
        time.sleep(0.02)
        return {"ok": True, "rows": [{"valor": 1}]}

    def query(_sql):
        observed["left"] = remaining_seconds()
        return [{"valor": 1}]

    item = {
        "id": "q1",
        "category": "sales_history",
        "comparison": "decimal_sum",
        "question": "uno",
        "execute_reference": True,
        "reference_sql": "SELECT 1 AS valor",
        "timeout_s": 0.2,
    }
    result = run_question(item, query=query, ask=ask, surface="engine")
    assert result["difference_class"] != "timeout"
    assert observed["left"] is not None
    assert observed["left"] < 0.2


def test_a_deadline_exhausted_by_generation_skips_reference_sql():
    called = []

    def ask(_question):
        time.sleep(0.05)
        return {"ok": True, "rows": [{"valor": 1}]}

    def query(_sql):
        called.append("query")
        return [{"valor": 1}]

    item = {
        "id": "q1",
        "category": "sales_history",
        "comparison": "decimal_sum",
        "question": "uno",
        "execute_reference": True,
        "reference_sql": "SELECT 1 AS valor",
        "timeout_s": 0.01,
    }
    result = run_question(item, query=query, ask=ask, surface="engine")
    assert result["difference_class"] == "timeout"
    assert called == []
