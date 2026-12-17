"""CLI for the BI acceptance benchmark.

Offline is the default. Live and full modes require --confirm-live and do not
print raw business rows.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, cast

_CACHE = Path(
    os.getenv("BI_ACCEPTANCE_CACHE", "~/.cache/depotru-bi-acceptance")
).expanduser()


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
            "unexecuted",
            "accuracy_denominator",
            "correct_supported",
            "incorrect_supported",
            "correct_refusals",
            "supported_numerical_accuracy",
            "capability_coverage",
            "business_accuracy",
        )
        if key in summary
    }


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
    resume = args.resume or args.command == "resume"
    summaries = []
    for surface in selected:
        checkpoint = Checkpoint(
            _CACHE / f"{surface}-checkpoint.json", _context(surface)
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
        )
        summary = _acceptance().combine_results(
            items,
            fresh.get("results") or [],
            reused,
            surface=surface,
        )
        artifact = _CACHE / f"{surface}-latest.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        temporary = artifact.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        os.replace(temporary, artifact)
        public = _public_summary(summary)
        public["executed_now"] = len(pending)
        public["reused_success"] = len(reused)
        summaries.append(public)
    print(
        json.dumps(
            {
                "mode": "live",
                "surfaces_exercised": selected,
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
