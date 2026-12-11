"""Evaluation harness.

Runs every scenario through the orchestrator and scores the run against the
fault list that generated it.  Everything here is reproducible offline:

    python3 eval/run_eval.py                 # writes eval/results.json + eval/report.md
    python3 eval/run_eval.py --json          # machine-readable summary on stdout

Metrics
-------
detection      precision / recall / F1 over (discrepancy kind, target) pairs,
               severity agreement on matched pairs, and false alarms on clean
               nights (the number a store manager actually cares about).
verification   grounding rate of claims on the first attempt, and how many
               adversarial writer faults the verifier caught before a human
               would have seen the document.
recovery       rewrite success rate, escalations, retries that recovered a
               failing tool, runs where the circuit breaker opened.
cost           tool calls, estimated tokens, wall-clock latency per run.
"""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shiftwright.orchestrator import Orchestrator  # noqa: E402

SCENARIO_DIR = ROOT / "data" / "scenarios"
OUT_JSON = ROOT / "eval" / "results.json"
OUT_MD = ROOT / "eval" / "report.md"


def keyset(items: list[dict[str, Any]]) -> set[tuple[str, str]]:
    return {(item["kind"], item["target"]) for item in items}


def run_all() -> dict[str, Any]:
    orchestrator = Orchestrator()
    rows: list[dict[str, Any]] = []
    for folder in sorted(SCENARIO_DIR.iterdir()):
        if not folder.is_dir():
            continue
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        started = time.perf_counter()
        result = orchestrator.run(folder)
        elapsed = (time.perf_counter() - started) * 1000

        expected = keyset(meta["expected"]["discrepancies"])
        found = keyset(result["result"].get("discrepancies", []))
        expected_sev = {(d["kind"], d["target"]): d["severity"] for d in meta["expected"]["discrepancies"]}
        found_sev = {(d["kind"], d["target"]): d["severity"] for d in result["result"].get("discrepancies", [])}
        verification = result["result"].get("verification") or {}
        first_attempt_fails = 0
        for step in result["steps"]:
            if step["agent"] == "verifier" and step["seq"] < 900:
                first_attempt_fails = len(step["data"].get("failed", []))
                break

        rows.append(
            {
                "scenario_id": meta["scenario_id"],
                "title": meta["title"],
                "category": meta["category"],
                "status": result["status"],
                "expected_status": meta["expected"].get("status", "ok"),
                "reason": result.get("reason", ""),
                "tp": len(expected & found),
                "fp": len(found - expected),
                "fn": len(expected - found),
                "extra": sorted(found - expected),
                "missing": sorted(expected - found),
                "severity_agreement": sum(
                    1 for key in expected & found if expected_sev[key] == found_sev.get(key)
                ),
                "writer_attempts": result["metrics"].get("writer_attempts", 1),
                "expected_attempts": meta["expected"].get("writer_attempts", 1),
                "first_attempt_fails": first_attempt_fails,
                "verification_verdict": verification.get("verdict", ""),
                "grounding_rate": verification.get("grounding_rate", 0.0),
                "claims": len(verification.get("claims", [])),
                "tool_calls": result["metrics"]["tool_calls"],
                "tokens": result["metrics"]["tokens"],
                "steps": result["metrics"]["steps"],
                "open_circuits": result["metrics"].get("open_circuits", []),
                "elapsed_ms": result["elapsed_ms"],
                "wall_ms": round(elapsed, 1),
                "actions": len((result["result"].get("handover") or {}).get("priority_actions", [])),
                "escalated": result["status"] == "escalated",
                "refused": result["status"] == "refused",
            }
        )

    refusal = _refusal_probe(orchestrator)
    return {"rows": rows, "refusal": refusal}


def _refusal_probe(orchestrator: Orchestrator) -> dict[str, Any]:
    """A run whose shift log is missing must refuse, not guess."""
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "s99"
        shutil.copytree(SCENARIO_DIR / "s01", target)
        (target / "log.csv").unlink()
        result = orchestrator.run(target)
    return {
        "status": result["status"],
        "reason": result.get("reason", ""),
        "steps": len(result.get("steps", [])),
        "ok": result["status"] == "refused",
    }


def summarise(data: dict[str, Any]) -> dict[str, Any]:
    rows = data["rows"]
    tp = sum(r["tp"] for r in rows)
    fp = sum(r["fp"] for r in rows)
    fn = sum(r["fn"] for r in rows)
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0

    clean = [r for r in rows if r["category"] == "clean"]
    adversarial = [r for r in rows if r["category"] == "adversarial"]
    resilience = [r for r in rows if r["category"] == "resilience"]
    detection = [r for r in rows if r["category"] != "refusal"]

    status_ok = sum(1 for r in rows if r["status"] == r["expected_status"])
    first_pass = sum(1 for r in detection if r["verification_verdict"] == "pass" and r["writer_attempts"] == 1)
    rewrites = [r for r in rows if r["writer_attempts"] > 1]
    rewrite_recovered = [r for r in rewrites if r["expected_status"] == "ok" and r["verification_verdict"] == "pass"]
    escalations = [r for r in rows if r["escalated"]]
    caught = [r for r in adversarial if r["first_attempt_fails"] > 0]

    latencies = [r["elapsed_ms"] for r in rows]
    p95 = statistics.quantiles(latencies, n=20)[-1] if len(latencies) > 1 else latencies[0]

    return {
        "scenarios": len(rows),
        "detection": {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "severity_agreement": round(
                sum(r["severity_agreement"] for r in rows) / tp if tp else 0.0, 4
            ),
            "clean_false_alarms": sum(r["fp"] for r in clean),
            "clean_scenarios": len(clean),
        },
        "verification": {
            "first_attempt_pass_rate": round(first_pass / len(detection), 4) if detection else 0.0,
            "mean_grounding": round(statistics.mean(r["grounding_rate"] for r in rows), 4),
            "claims_checked": sum(r["claims"] for r in rows),
            "adversarial_caught": len(caught),
            "adversarial_total": len(adversarial),
            "catch_rate": round(len(caught) / len(adversarial), 4) if adversarial else 0.0,
            "rewrite_success": f"{len(rewrite_recovered)}/{len([r for r in rewrites if r['expected_status']=='ok'])}",
        },
        "control": {
            "status_accuracy": round(status_ok / len(rows), 4),
            "escalations": len(escalations),
            "expected_escalations": sum(1 for r in rows if r["expected_status"] == "escalated"),
            "refusal_probe": data["refusal"],
            "resilience_scenarios": len(resilience),
            "circuit_breakers_opened": sum(1 for r in rows if r["open_circuits"]),
        },
        "cost": {
            "tool_calls_mean": round(statistics.mean(r["tool_calls"] for r in rows), 1),
            "tokens_mean": round(statistics.mean(r["tokens"] for r in rows), 1),
            "latency_mean_ms": round(statistics.mean(latencies), 1),
            "latency_p95_ms": round(p95, 1),
        },
    }


def write_report(summary: dict[str, Any], data: dict[str, Any]) -> None:
    lines = [
        "# Shiftwright evaluation report",
        "",
        "Generated by `python3 eval/run_eval.py` — every number below is reproducible offline",
        "with the deterministic template provider (`SHIFTWRIGHT_LLM_*` unset).",
        "",
        f"- Scenarios: **{summary['scenarios']}** (synthetic convenience-store night shifts)",
        f"- Detection: precision **{summary['detection']['precision']:.3f}**, recall **{summary['detection']['recall']:.3f}**, "
        f"F1 **{summary['detection']['f1']:.3f}** over {summary['detection']['tp']} matched findings",
        f"- Clean-night false alarms: **{summary['detection']['clean_false_alarms']}** "
        f"across {summary['detection']['clean_scenarios']} clean shifts",
        f"- Severity agreement on matched findings: **{summary['detection']['severity_agreement']:.3f}**",
        f"- Adversarial writer faults caught by the verifier: **{summary['verification']['adversarial_caught']}/"
        f"{summary['verification']['adversarial_total']}**",
        f"- First-attempt verification pass rate: **{summary['verification']['first_attempt_pass_rate']:.3f}**",
        f"- Rewrites that recovered a failing handover: **{summary['verification']['rewrite_success']}**",
        f"- Run-status accuracy: **{summary['control']['status_accuracy']:.3f}** "
        f"(escalations {summary['control']['escalations']} vs expected {summary['control']['expected_escalations']})",
        f"- Refusal on missing log: **{'yes' if summary['control']['refusal_probe']['ok'] else 'NO'}** "
        f"({summary['control']['refusal_probe']['status']})",
        f"- Cost per run: {summary['cost']['tool_calls_mean']} tool calls, "
        f"{summary['cost']['tokens_mean']:.0f} tokens, {summary['cost']['latency_mean_ms']:.0f} ms mean / "
        f"{summary['cost']['latency_p95_ms']:.0f} ms p95",
        "",
        "## Per scenario",
        "",
        "| id | category | expected | status | TP | FP | FN | attempts | verdict | tool calls | ms |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in data["rows"]:
        lines.append(
            f"| {row['scenario_id']} | {row['category']} | {len(row['missing']) + row['tp']} | "
            f"{row['status']} | {row['tp']} | {row['fp']} | {row['fn']} | {row['writer_attempts']} | "
            f"{row['verification_verdict']} | {row['tool_calls']} | {row['elapsed_ms']} |"
        )
    lines += [
        "",
        "## How to read this",
        "",
        "* **TP/FP/FN** are counted over `(kind, target)` pairs — a finding is only correct if it",
        "  names the right anomaly *and* the right object (ticket, SKU, PO, evidence row).",
        "* **Clean false alarms** matter more than recall in this domain: a night with nothing wrong",
        "  must produce a one-line handover, otherwise managers stop reading them.",
        "* **Adversarial** scenarios corrupt the writer (fabricated number, dropped finding, fake",
        "  citation). The verifier runs before any human sees the document, so a caught fault is a",
        "  prevented incident; the persistent case shows the escalation path.",
        "* **Resilience** scenarios break the tool layer (flaky ticket API, dead alert feed) and the",
        "  refusal probe removes the shift log entirely.",
        "",
    ]
    OUT_MD.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="print summary only")
    args = parser.parse_args()

    data = run_all()
    summary = summarise(data)
    payload = {"summary": summary, "detail": data}
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    write_report(summary, data)

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print(f"\nwrote {OUT_JSON.relative_to(ROOT)} and {OUT_MD.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
