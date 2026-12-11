"""Command line entry point.

    python3 -m shiftwright list
    python3 -m shiftwright run data/scenarios/s15
    python3 -m shiftwright run data/scenarios/s15 --json > trace.json
    python3 -m shiftwright export --out docs
    python3 -m shiftwright eval
    python3 -m shiftwright serve --port 8787      # optional live API adapter
"""
from __future__ import annotations

import argparse
import json
import runpy
import sys
from pathlib import Path

from .export_web import ROOT, export
from .orchestrator import Orchestrator


def _scenarios() -> list[Path]:
    base = ROOT / "data" / "scenarios"
    return sorted(p for p in base.iterdir() if p.is_dir())


def cmd_list(_: argparse.Namespace) -> None:
    for folder in _scenarios():
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        print(f"{meta['scenario_id']}  {meta['category']:13s} {meta['title']}")
    print(f"\n{len(_scenarios())} scenarios in {ROOT / 'data' / 'scenarios'}")


def cmd_run(args: argparse.Namespace) -> None:
    target = Path(args.scenario)
    if not target.exists():
        matches = [p for p in _scenarios() if p.name.endswith(args.scenario.lower())]
        if not matches:
            sys.exit(f"scenario not found: {args.scenario}")
        target = matches[0]
    result = Orchestrator(allow_external=args.allow_external).run(target)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(f"run {result['run_id']}  status={result['status']}  {result['reason']}")
    for step in result["steps"]:
        print(f"  {step['seq']:2d}. {step['agent']:12s} {step['action']:9s} {step['status']:9s} "
              f"{step['ms']:7.1f}ms  {step['detail']}")
    handover = result["result"].get("handover") or {}
    if handover:
        print(f"\n  {handover.get('headline', '')}")
        for action in handover.get("priority_actions", []):
            print(f"  [{action['priority']}] {action['title']} → {action['owner']} ({action['due']})")
        for item in handover.get("unknowns", []):
            print(f"  ? {item}")
    metrics = result["metrics"]
    print(f"\n  {metrics['tool_calls']} tool calls · {metrics['tokens']} tokens · {result['elapsed_ms']} ms")


def cmd_export(args: argparse.Namespace) -> None:
    path = export(args.out, run_traces=not args.no_traces)
    print(f"wrote {path} ({path.stat().st_size / 1024:.0f} KB)")


def cmd_eval(_: argparse.Namespace) -> None:
    saved = sys.argv[:]
    sys.argv = ["run_eval.py"]
    try:
        runpy.run_path(str(ROOT / "eval" / "run_eval.py"), run_name="__main__")
    finally:
        sys.argv = saved


def cmd_serve(args: argparse.Namespace) -> None:
    from .server import serve

    serve(port=args.port, host=args.host)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="shiftwright", description="24/7 multi-agent shift handover")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="list scenarios")
    p_list.set_defaults(func=cmd_list)

    p_run = sub.add_parser("run", help="run one scenario")
    p_run.add_argument("scenario")
    p_run.add_argument("--json", action="store_true")
    p_run.add_argument("--allow-external", action="store_true", help="permit the handover delivery tool")
    p_run.set_defaults(func=cmd_run)

    p_export = sub.add_parser("export", help="write the static demo dataset")
    p_export.add_argument("--out", default="docs")
    p_export.add_argument("--no-traces", action="store_true")
    p_export.set_defaults(func=cmd_export)

    p_eval = sub.add_parser("eval", help="run the evaluation harness")
    p_eval.set_defaults(func=cmd_eval)

    p_serve = sub.add_parser("serve", help="run the optional HTTP API")
    p_serve.add_argument("--port", type=int, default=8787)
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.set_defaults(func=cmd_serve)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
