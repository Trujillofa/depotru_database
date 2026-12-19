"""CLI for the BI acceptance benchmark.

Offline is the default. Live and full modes require --confirm-live and do not
print raw business rows.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

_CACHE = Path(
    os.getenv("BI_ACCEPTANCE_CACHE", "~/.cache/depotru-bi-acceptance")
).expanduser()


def _cache_root() -> Path:
    return Path(os.getenv("BI_ACCEPTANCE_CACHE", str(_CACHE))).expanduser()


def _git_head() -> str | None:
    repo = Path(__file__).resolve().parents[3]
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    return value or None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Depotru BI acceptance benchmark")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("offline")
    live = sub.add_parser("live")
    _live_flags(live)
    full = sub.add_parser("full")
    _live_flags(full)
    category = sub.add_parser("category")
    category.add_argument("name")
    _live_flags(category)
    single = sub.add_parser("single")
    single.add_argument("question_id")
    _live_flags(single)
    resume = sub.add_parser("resume")
    _live_flags(resume)
    compare = sub.add_parser("compare")
    compare.add_argument("artifact")
    return parser


def _live_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--confirm-live", action="store_true")
    parser.add_argument(
        "--surface",
        choices=("engine", "vanna_http", "bff_http", "inbox_http", "all"),
        default="engine",
    )
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--interval",
        type=float,
        default=float(os.getenv("BI_ACCEPTANCE_REQUEST_INTERVAL_S", "0")),
    )
    parser.add_argument("--continue-on-quota", action="store_true")


def _prepare_import_env() -> None:
    """Offline import must not require a production provider key."""
    provider = os.getenv("AI_PROVIDER", "grok").lower()
    key_name = {
        "grok": "GROK_API_KEY",
        "openai": "OPENAI_API_KEY",
        "deepseek": "DEEPSEEK_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "groq": "GROQ_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
    }.get(provider)
    if key_name and not os.getenv(key_name):
        os.environ["AI_PROVIDER"] = "ollama"
    os.environ.setdefault("DB_HOST", "127.0.0.1")
    os.environ.setdefault("DB_PORT", "1433")
    os.environ.setdefault("DB_NAME", "offline")
    os.environ.setdefault("DB_USER", "offline")
    os.environ.setdefault("DB_PASSWORD", "offline")


def _acceptance():
    _prepare_import_env()
    from business_analyzer.bi_acceptance import runner

    return runner


def _query(sql: str) -> list[dict]:
    from business_analyzer.bi_acceptance.surfaces import readonly_query

    return cast(list[dict[str, Any]], readonly_query(sql))


def _context(surface: str):
    from business_analyzer.bi_acceptance.catalog import (
        REPORTING_CUTOFF,
        dataset_fingerprint,
        reference_version,
    )
    from business_analyzer.bi_acceptance.checkpoint import RunContext
    from business_analyzer.bi_acceptance.runner import code_revision

    return RunContext(
        surface=surface,
        dataset_fingerprint=dataset_fingerprint(),
        code_revision=code_revision(),
        reference_version=reference_version(),
        reporting_cutoff=REPORTING_CUTOFF,
    )


def _public_summary(summary: dict) -> dict:
    return {
        key: summary[key]
        for key in (
            "surface",
            "total",
            "supported",
            "unsupported",
            "ambiguous",
            "unavailable",
            "failed",
            "failed_answers",
            "failed_refusals",
            "unexecuted",
            "unexecuted_answers",
            "unexecuted_refusals",
            "expected_answers",
            "expected_refusals",
            "accuracy_denominator",
            "correct_supported",
            "incorrect_supported",
            "correct_refusals",
            "answer_accuracy",
            "refusal_accuracy",
            "overall_accuracy",
            "supported_numerical_accuracy",
            "capability_coverage",
            "business_accuracy",
            "paused",
            "pause_reason",
        )
        if key in summary
    }


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _live(args: argparse.Namespace, items: list[dict]) -> int:
    if not args.confirm_live:
        print("live mode requires --confirm-live", file=sys.stderr)
        return 2
    if args.limit:
        items = items[: args.limit]
    if not items:
        print("no questions selected", file=sys.stderr)
        return 2
    from business_analyzer.bi_acceptance.checkpoint import Checkpoint
    from business_analyzer.bi_acceptance.surfaces import SURFACES, ask_for

    selected = list(SURFACES) if args.surface == "all" else [args.surface]
    from business_analyzer.core.row_limits import (
        RowLimitConfigurationError,
        validate_live_limits,
    )

    try:
        live_limits = validate_live_limits(selected)
    except RowLimitConfigurationError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    resume = args.resume or args.command == "resume"
    cache_root = _cache_root()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + f"-{os.getpid()}"
    run_dir = cache_root / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "schema": 1,
        "run_id": run_id,
        "mode": args.command,
        "surfaces": selected,
        "question_ids": [str(item["id"]) for item in items],
        "limit": int(args.limit),
        "resume": bool(resume),
        "interval_s": float(args.interval),
        "continue_on_quota": bool(args.continue_on_quota),
        "limits": live_limits,
        "database_commit": _git_head(),
        "inbox_commit": os.getenv("BI_ACCEPTANCE_INBOX_COMMIT") or None,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "contexts": {surface: _context(surface).__dict__ for surface in selected},
    }
    summaries = []
    try:
        for surface in selected:
            checkpoint = Checkpoint(
                cache_root / f"{surface}-checkpoint.json", _context(surface)
            )
            pending = checkpoint.pending(items) if resume else list(items)
            reused = checkpoint.reused_results(items) if resume else []
            ask = ask_for(surface)

            def _remember(result: dict, checkpoint: Checkpoint = checkpoint) -> None:
                checkpoint.record(result)

            fresh = _acceptance().run_set(
                pending,
                query=_query,
                ask=ask,
                surface=surface,
                on_result=_remember,
                min_interval_s=float(args.interval),
                stop_on_quota=not bool(args.continue_on_quota),
            )
            summary = _acceptance().combine_results(
                items,
                fresh.get("results") or [],
                reused,
                surface=surface,
            )
            if fresh.get("paused"):
                summary["paused"] = True
                summary["pause_reason"] = fresh.get("pause_reason")
            else:
                summary["paused"] = False
                summary["pause_reason"] = None
            artifact = cache_root / f"{surface}-latest.json"
            _write_json(artifact, summary)
            _write_json(run_dir / f"{surface}-summary.json", summary)
            if checkpoint.path.exists():
                shutil.copy2(checkpoint.path, run_dir / f"{surface}-checkpoint.json")
            public = _public_summary(summary)
            public["executed_now"] = len(fresh.get("results") or [])
            public["reused_success"] = len(reused)
            summaries.append(public)
    except Exception as exc:
        manifest["finished_at"] = datetime.now(timezone.utc).isoformat()
        manifest["error_type"] = type(exc).__name__
        _write_json(run_dir / "manifest.json", manifest)
        raise
    manifest["finished_at"] = datetime.now(timezone.utc).isoformat()
    manifest["summaries"] = summaries
    manifest["paused"] = any(item.get("paused") for item in summaries)
    _write_json(run_dir / "manifest.json", manifest)
    print(
        json.dumps(
            {
                "mode": "live",
                "surfaces_exercised": selected,
                "run_dir": str(run_dir),
                "summaries": summaries,
            },
            indent=2,
        )
    )
    if not summaries or any(item.get("total", 0) == 0 for item in summaries):
        return 1
    return (
        0
        if all(
            item["failed"] == 0 and item["unexecuted"] == 0 and item["total"] > 0
            for item in summaries
        )
        else 1
    )


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "offline":
        report = _acceptance().offline_report()
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 1
    if args.command == "compare":
        path = Path(args.artifact)
        data = json.loads(path.read_text(encoding="utf-8"))
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            print("artifact has no results", file=sys.stderr)
            return 2
        passed = sum(1 for item in results if item.get("passed") is True)
        print(
            json.dumps(
                {
                    "total": len(results),
                    "passed": passed,
                    "failed": len(results) - passed,
                },
                indent=2,
            )
        )
        return 0 if passed == len(results) else 1
    acceptance = _acceptance()
    if args.command == "category":
        items = acceptance.select_questions(category=args.name)
    elif args.command == "single":
        items = acceptance.select_questions(question_id=args.question_id)
    else:
        items = acceptance.select_questions()
    if not items:
        print("no questions selected", file=sys.stderr)
        return 2
    return _live(args, items)


if __name__ == "__main__":
    raise SystemExit(main())
