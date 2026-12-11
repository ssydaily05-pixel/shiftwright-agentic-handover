"""Export the dataset, engine traces and eval summary for the static demo.

The browser demo must work from GitHub Pages with no build step and no API, so
everything it needs is embedded in two JS files.

    python3 -m shiftwright export --out docs
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .ingest import load_artifacts
from .orchestrator import Orchestrator

ROOT = Path(__file__).resolve().parents[1]
SCENARIO_DIR = ROOT / "data" / "scenarios"


def build_payload(run_traces: bool = True) -> dict[str, Any]:
    orchestrator = Orchestrator()
    scenarios: list[dict[str, Any]] = []
    for folder in sorted(SCENARIO_DIR.iterdir()):
        if not folder.is_dir():
            continue
        raw = load_artifacts(folder)
        meta = raw["meta"]
        entry: dict[str, Any] = {
            "id": meta["scenario_id"],
            "title": meta["title"],
            "category": meta["category"],
            "description": meta["description"],
            "meta": meta,
            "log": raw["log"],
            "tickets": raw["tickets"],
            "alerts": raw["alerts"],
            "inventory": raw["inventory"],
        }
        if run_traces:
            entry["trace"] = orchestrator.run(folder)
        scenarios.append(entry)

    eval_path = ROOT / "eval" / "results.json"
    evaluation = json.loads(eval_path.read_text(encoding="utf-8"))["summary"] if eval_path.is_file() else {}
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "engine": "shiftwright-python",
        "scenarios": scenarios,
        "eval": evaluation,
    }


def export(out: str | Path = "docs", run_traces: bool = True) -> Path:
    out_dir = Path(out)
    data_dir = out_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    payload = build_payload(run_traces=run_traces)
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    target = data_dir / "scenarios.js"
    target.write_text("window.SHIFTWRIGHT_DATA = " + blob + ";\n", encoding="utf-8")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    return target


def main() -> None:
    path = export()
    print(f"wrote {path} ({path.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
