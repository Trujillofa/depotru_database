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
        "--surface", choices=("vanna", "inbox", "both"), default="vanna"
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
    from business_analyzer.core.db_factory import get_database

    db = get_database()
    rows = db.execute_query(sql)
    return list(rows or [])


def _ask_vanna(question: str) -> dict:
    from business_analyzer.ai.bi_api import ask_nl

    result = ask_nl(question)
    return result if isinstance(result, dict) else {"ok": False, "failure_kind": "ai"}


def _ask_inbox(question: str) -> dict:
    import urllib.request

    base = os.environ["BI_BENCH_BFF_URL"].rstrip("/")
    key = os.environ["BI_BENCH_API_KEY"]
    audience = os.getenv("BI_BENCH_AUDIENCE", "bi")
    body = json.dumps({"question": question}).encode("utf-8")
    request = urllib.request.Request(
        f"{base}/v1/bi/ask",
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-API-Key": key,
            "X-Audience": audience,
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        payload = json.loads(response.read().decode("utf-8"))
    result = payload.get("result") if isinstance(payload, dict) else None
    return result if isinstance(result, dict) else {"ok": False, "failure_kind": "ai"}


def _live(args: argparse.Namespace, items: list[dict]) -> int:
    if not args.confirm_live:
        print("live mode requires --confirm-live", file=sys.stderr)
        return 2
    if args.limit:
        items = items[: args.limit]
    state_path = _CACHE / "state.json"
    acceptance = _acceptance()
    done = (
        acceptance.load_state(state_path)
        if args.resume or args.command == "resume"
        else set()
    )
    if done:
        items = [item for item in items if item["id"] not in done]
    surfaces = ["vanna", "inbox"] if args.surface == "both" else [args.surface]
    summaries = []
    for surface in surfaces:
        ask = _ask_inbox if surface == "inbox" else _ask_vanna

        def _remember(result: dict, surface: str = surface) -> None:
            done.add(f"{surface}:{result['id']}")
            acceptance.save_state(state_path, done)

        summary = acceptance.run_set(
            items, query=_query, ask=ask, surface=surface, on_result=_remember
        )
        artifact = _CACHE / f"{surface}-latest.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        summaries.append(
            {
                "surface": surface,
                "total": summary["total"],
                "passed": summary["passed"],
                "failed": summary["failed"],
            }
        )
    print(json.dumps({"mode": "live", "summaries": summaries}, indent=2))
    return 0 if all(item["failed"] == 0 for item in summaries) else 1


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
