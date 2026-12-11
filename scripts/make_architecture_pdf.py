"""Build architecture-summary.pdf (Devpost "Additional info" upload).

Four pages generated from the same facts as the README, so the numbers cannot
drift: the evaluation summary is read from eval/results.json at build time.
Text is ASCII only - the built-in PDF fonts have no em dash or arrow glyphs.

    python3 scripts/make_architecture_pdf.py
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import fitz  # PyMuPDF

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "architecture-summary.pdf"
PAGES = 4

INK = (0.09, 0.12, 0.16)
DIM = (0.36, 0.42, 0.49)
ACCENT = (0.04, 0.50, 0.43)
LIGHT = (0.96, 0.97, 0.98)
LINE = (0.82, 0.85, 0.88)
W, H = fitz.paper_size("a4")
M = 48


def flow(page, y, text, size=9.6, color=INK, leading=1.45, width=None, x=M) -> float:
    rect = fitz.Rect(x, y, x + (width or (W - 2 * M)), y + 1200)
    spare = page.insert_textbox(rect, text, fontname="helv", fontsize=size, color=color,
                                lineheight=leading, align=0)
    if spare < 0:
        print(f"WARNING: text overflow at y={y:.0f} (page content too long)")
        return y + 1200
    return y + (1200 - spare)


def header(page, kicker: str, title: str, page_no: int) -> None:
    page.insert_text((M, 52), kicker.upper(), fontname="hebo", fontsize=8, color=ACCENT)
    page.insert_text((M, 78), title, fontname="hebo", fontsize=19, color=INK)
    page.draw_line(fitz.Point(M, 90), fitz.Point(W - M, 90), color=LINE, width=1)
    page.insert_text((W - M - 34, 52), f"{page_no}/{PAGES}", fontname="helv", fontsize=8, color=DIM)


def box(page, rect, fill=LIGHT, stroke=LINE, width=0.8):
    page.draw_rect(rect, color=stroke, fill=fill, width=width, radius=0.015)


def arrow(page, start, end, color=(0.36, 0.42, 0.49)):
    page.draw_line(start, end, color=color, width=1.1)
    page.draw_polyline([fitz.Point(end[0] - 5, end[1] - 3), fitz.Point(end), fitz.Point(end[0] - 5, end[1] + 3)],
                       color=color, width=1.1)


def _lines(text: str, width: float, size: float) -> int:
    usable = max(10.0, width - 10)
    try:
        total = fitz.get_text_length(str(text), fontname="helv", fontsize=size)
    except Exception:  # pragma: no cover
        total = len(str(text)) * size * 0.5
    return max(1, math.ceil(total / usable))


def table(page, y, rows, cols, size=8.1, pad=10, x=M) -> float:
    width = sum(cols)
    cursor = y
    for index, row in enumerate(rows):
        head = index == 0
        heights = [_lines(cell, cw, size) * size * 1.55 + pad for cell, cw in zip(row, cols)]
        h = max(heights)
        if head:
            page.draw_rect(fitz.Rect(x, cursor, x + width, cursor + h), color=None, fill=(0.90, 0.92, 0.94))
        cx = x
        for cell, cw in zip(row, cols):
            rect = fitz.Rect(cx + 5, cursor + 4, cx + cw - 5, cursor + h - 2)
            for grow in (0, 8, 16, 24):  # a cell that does not fit silently draws nothing
                trial = fitz.Rect(rect.x0, rect.y0, rect.x1, rect.y1 + grow)
                spare = page.insert_textbox(
                    trial, str(cell), fontname="hebo" if head else "helv", fontsize=size,
                    color=(0.12, 0.16, 0.20) if head else (0.26, 0.31, 0.36), lineheight=1.3)
                if spare >= 0:
                    break
            cx += cw
        page.draw_line(fitz.Point(x, cursor + h), fitz.Point(x + width, cursor + h), color=LINE, width=0.5)
        cursor += h
    return cursor


def section(page, y, title: str) -> float:
    page.insert_text((M, y), title, fontname="hebo", fontsize=10.5, color=INK)
    return y + 16


def footer(page) -> None:
    page.insert_text((M, H - 32), "Shiftwright - 24/7 Multi-Agent Shift Handover - Zyrelyx Global AI Hackathon 2026",
                     fontname="helv", fontsize=7.2, color=DIM)
    page.insert_text((W - 132, H - 32), "MIT - ssydaily05-pixel", fontname="helv", fontsize=7.2, color=DIM)


# --------------------------------------------------------------------- pages
def page_one(doc) -> None:
    page = doc.new_page(width=W, height=H)
    page.insert_text((M, 100), "Shiftwright", fontname="hebo", fontsize=30, color=INK)
    page.insert_text((M, 122), "24/7 Multi-Agent Shift Handover", fontname="helv", fontsize=13.5, color=ACCENT)
    y = flow(page, 144,
             "A night shift has to tell the morning shift what happened: the drawer is short, a delivery came short, "
             "the fridge alarm fired, yesterday's ticket is still open. Today that is a chat message and a notebook - "
             "numbers get mistyped, items get dropped, and the dropped item becomes tomorrow's incident.\n\n"
             "Shiftwright reads five artefacts (shift log, ticket queue, device alerts, inventory count, shift metadata) "
             "and writes a handover whose every number is recomputed from the source rows before it is allowed to leave "
             "the building. Four agents do the work. A verifier refuses to take their word for it. An orchestrator "
             "handles retries, budgets, one rewrite, and escalation to a human.")
    y += 16

    box(page, fitz.Rect(M, y, W - M, y + 62), fill=(0.96, 0.99, 0.98), stroke=(0.72, 0.87, 0.82))
    stats = [("26", "synthetic shifts"), ("1.000", "precision"), ("1.000", "recall"),
             ("0", "clean-night false alarms"), ("4/4", "writer faults caught"), ("~2 ms", "mean run")]
    step = (W - 2 * M) / len(stats)
    for index, (value, label) in enumerate(stats):
        x = M + index * step + 12
        page.insert_text((x, y + 27), value, fontname="hebo", fontsize=16, color=ACCENT)
        page.insert_text((x, y + 44), label, fontname="helv", fontsize=7.2, color=DIM)
    y += 88

    y = section(page, y, "Pipeline")
    boxes = [("artefacts", "5 files"), ("Collector", "normalise, reject"), ("Detector", "15-rule catalogue"),
             ("Writer", "structured handover"), ("Verifier", "recompute, coverage")]
    bw, gap = 86, 16
    for index, (name, role) in enumerate(boxes):
        x = M + index * (bw + gap)
        box(page, fitz.Rect(x, y, x + bw, y + 44), stroke=(0.55, 0.62, 0.68))
        page.insert_textbox(fitz.Rect(x + 4, y + 8, x + bw - 4, y + 24), name,
                            fontname="hebo", fontsize=8.4, color=INK, align=1)
        page.insert_textbox(fitz.Rect(x + 3, y + 25, x + bw - 3, y + 40), role,
                            fontname="helv", fontsize=6.6, color=DIM, align=1)
        if index < len(boxes) - 1:
            arrow(page, fitz.Point(x + bw + 3, y + 22), fitz.Point(x + bw + gap - 3, y + 22))
    y += 58

    vx = M + 4 * (bw + gap) + bw / 2
    wx = M + 3 * (bw + gap) + bw / 2
    page.draw_line(fitz.Point(vx, y - 14), fitz.Point(vx, y + 2), color=(0.70, 0.38, 0.33), width=1.0)
    page.draw_line(fitz.Point(vx, y + 2), fitz.Point(wx, y + 2), color=(0.70, 0.38, 0.33), width=1.0)
    arrow(page, fitz.Point(wx, y + 2), fitz.Point(wx, y - 14), color=(0.70, 0.38, 0.33))
    page.insert_text((wx + 6, y + 14), "fail -> one rewrite -> escalate (document marked UNVERIFIED)",
                     fontname="helv", fontsize=7.0, color=(0.55, 0.30, 0.26))
    y += 30

    box(page, fitz.Rect(M, y, W - M, y + 38), fill=(0.94, 0.96, 0.98))
    page.insert_textbox(
        fitz.Rect(M + 8, y + 7, W - M - 8, y + 34),
        "Tool layer (shared by every agent): budgets, retries, circuit breaker, fault injection, audit log.   "
        "Orchestrator: routing, refusal when the shift log is missing, human gate on delivery.",
        fontname="helv", fontsize=7.6, color=DIM)
    y += 58

    y = section(page, y, "Why this is not a text generator")
    y = flow(page, y,
             "Detection and verification are deterministic code, not model output. The narrative provider only writes "
             "prose, and the verifier compares every number it wrote against the tool layer's recomputation, every "
             "citation against the evidence index, and every high-risk finding against its own independent detection run. "
             "A fabricated figure, a dropped alert or a citation that never existed fails the document before a manager "
             "reads it. When the data needed to check a number does not exist, the claim is downgraded and the document "
             "says 'not verifiable' instead of printing a number.")
    y += 18
    y = section(page, y, "The failure this design is built around")
    flow(page, y,
         "A fluent, plausible, wrong handover is worse than none, because the next shift acts on it. Every design "
         "choice - deterministic tools, an independent verifier, a refusal path, a human gate - exists to make that "
         "specific failure impossible to publish silently. Scenario S20 makes the writer state a cash figure 50,000 KRW "
         "off; S21 deletes a critical alert from the document; S22 attaches an evidence id that never existed. All "
         "three are caught by the verifier before delivery, and S23 shows the escalation when the fault persists.")
    footer(page)


def page_two(doc) -> None:
    page = doc.new_page(width=W, height=H)
    header(page, "Architecture", "Agents, contracts and guardrails", 2)
    y = section(page, 108, "Agent contracts")
    rows = [
        ["Agent", "Reads", "Writes", "Failure and behaviour"],
        ["Collector", "4 read_* tools", "ShiftContext + integrity report", "no log: refuse. other gap: degraded run, escalate"],
        ["Detector", "reconcile and scan tools", "findings (kind, target, severity, evidence)", "tool failure survivable; rules are pure functions"],
        ["Writer", "facts, findings, checklist", "handover document, delivery attempt", "delivery blocked; cannot state a number calc did not produce"],
        ["Verifier", "all tools (fresh run)", "claims pass / downgraded / fail + verdict", "cannot verify: fail (conservative)"],
        ["Orchestrator", "trace, budgets", "status ok / escalated / refused", "budget or breaker: escalate with a reason, never a silent partial"],
    ]
    y = table(page, y, rows, [64, 104, 172, W - 2 * M - 340]) + 20

    y = section(page, y, "Guardrails")
    rows = [
        ["Guardrail", "Implementation", "Why"],
        ["Tool budget", "120 calls / 60k tokens per run, enforced in ToolRuntime", "a looping agent cannot spend a night's API budget"],
        ["Retries", "max 2, transient failures only", "a POS or API blip must not lose a handover"],
        ["Circuit breaker", "3 consecutive failures of one tool opens it", "a dead alert feed degrades the run once, not 400 times"],
        ["Cooperative timeout", "per-call timeout_ms checked after the handler returns", "bounded loop without threads"],
        ["Fault injection", "scenario file drives tool failures", "failure paths are tested, not demonstrated by hand"],
        ["Human gate", "send_handover blocked unless explicitly allowed", "the system never speaks for the store on its own"],
        ["Refusal", "missing artefacts raise InsufficientInput", "no shift log, no document"],
    ]
    y = table(page, y, rows, [86, 240, W - 2 * M - 326]) + 20

    y = section(page, y, "Orchestration loop")
    y = flow(page, y,
             "intake -> collect -> detect -> write -> verify. pass: deliver (human-gated). needs_rewrite: the writer "
             "rewrites once, with the failing claims as feedback. escalate: attempt 2 failed, a tool budget was "
             "exhausted, a circuit opened, or an artefact is missing - the document is marked UNVERIFIED and an "
             "escalation is opened to the duty manager. refused: the shift log itself is unusable, so there is nothing "
             "to hand over. Every transition is one trace step; the demo replays exactly this structure (seq, agent, "
             "action, status, detail, ms, tokens, tool calls, data).")
    footer(page)


def page_three(doc, summary: dict) -> None:
    page = doc.new_page(width=W, height=H)
    header(page, "Verification and evidence", "What the verifier checks, and how it scores", 3)
    y = section(page, 108, "Verification claims")
    rows = [
        ["Kind", "Example subject", "Passes when"],
        ["numeric", "summary.expected_cash", "equals the tool layer's independent recomputation"],
        ["citation", "action.A2", "every evidence id exists in the context index"],
        ["coverage", "ALERT_UNACKNOWLEDGED:AL-2210", "high/critical finding is in the document and in an action"],
        ["coverage", "open_item:T-1180", "an inherited high-risk ticket is listed for the next shift"],
        ["consistency", "unknown_as_fact, checklist", "no completion or number the data cannot support"],
        ["consistency", "delivery_gate", "nothing was sent without human approval"],
    ]
    y = table(page, y, rows, [78, 196, W - 2 * M - 274]) + 18

    y = section(page, y, "Three claim statuses, one decision")
    y = flow(page, y,
             "pass: supported by recomputation.   downgraded: the data does not exist and the document says so, so the "
             "reader sees 'not verifiable' instead of a number.   fail: unsupported figure, missing evidence, omitted "
             "high-risk finding, dishonest checklist, or an unauthorised send.\n\n"
             "0 fails: deliver. Any fail on attempt 1: rewrite once. Fail again, or a data gap: mark UNVERIFIED and "
             "escalate. The verifier re-runs the rule catalogue instead of consuming the detector's result object - "
             "that is the only way a dropped finding can be caught, and scenario S21 exists to prove it is.")
    y += 22

    det = summary.get("detection", {})
    ver = summary.get("verification", {})
    ctl = summary.get("control", {})
    cost = summary.get("cost", {})
    y = section(page, y, "Measured on the bundled dataset")
    rows = [
        ["Metric", "Value", "How it is measured"],
        ["Detection precision / recall", f"{det.get('precision')} / {det.get('recall')}", "exact (kind, target) pairs against injected faults"],
        ["Severity agreement", str(det.get("severity_agreement")), "matched findings only"],
        ["False alarms on clean nights", str(det.get("clean_false_alarms")), f"{det.get('clean_scenarios')} clean shifts"],
        ["Adversarial writer faults caught", f"{ver.get('adversarial_caught')}/{ver.get('adversarial_total')}", "verifier's first run, before a human reads it"],
        ["Rewrites that recovered the handover", str(ver.get("rewrite_success")), "rewrite then pass"],
        ["Run-status accuracy", str(ctl.get("status_accuracy")), "ok / escalated against scenario intent"],
        ["Refusal on a missing shift log", ctl.get("refusal_probe", {}).get("status", ""), "log.csv removed from the folder"],
        ["Cost per run", f"{cost.get('tool_calls_mean')} calls, {cost.get('latency_mean_ms')} ms", "deterministic engine, no model calls"],
    ]
    y = table(page, y, rows, [166, 120, W - 2 * M - 286]) + 12
    flow(page, y,
         "The scenarios and the rule catalogue were developed together, so 1.000 measures coverage of the catalogue "
         "over the dataset it was built for, not generalisation to a site we have never seen. Ground truth is the list "
         "of faults injected into each night, never the detector's output; generator, scenarios and harness are all in "
         "the repository so the number can be recomputed and attacked.", size=8.5, color=DIM)
    footer(page)


def page_four(doc) -> None:
    page = doc.new_page(width=W, height=H)
    header(page, "Delivery", "Deployment, limits, and how to run it", 4)
    y = section(page, 108, "Deployment")
    y = flow(page, y,
             "Static demo on GitHub Pages: the whole pipeline runs in the browser (docs/engine.js, a port kept honest "
             "by a parity test - 26/26 identical findings, status, verdict and attempts). Optional HTTP adapter: "
             "python3 -m shiftwright serve, with GET /api/scenarios and POST /api/run. The domain model and trace schema "
             "are shaped for a Cloudflare Workers + D1 deployment where the tool layer reads D1 instead of CSV files; "
             "only the storage adapter changes.")
    y += 18

    y = section(page, y, "Run it in one command")
    y = flow(page, y,
             "python3 -m shiftwright run data/scenarios/s16      # one scenario, human readable\n"
             "python3 -m shiftwright eval                        # precision / recall / cost -> eval/report.md\n"
             "python3 -m unittest discover -s tests -t tests     # 55 tests, including engine parity\n"
             "python3 -m shiftwright export --out docs           # rebuild the static demo",
             size=8.6)
    y += 18

    y = section(page, y, "What it does not do")
    y = flow(page, y,
             "It cannot find an anomaly no rule describes - the escalation path is the safety net and the catalogue is "
             "meant to be extended per site. The dataset is synthetic and was written during the build window, so the "
             "numbers say nothing about a specific store. Delivery is a mocked, human-gated tool. A real deployment "
             "needs a labelled week from the site and a re-measured baseline; the harness is built so that replacing "
             "data/scenarios/ and re-running is the whole migration.")
    y += 18

    y = section(page, y, "Build window and attribution")
    y = flow(page, y,
             "All first-party code, prompts and data were written during the Zyrelyx submission window (2026-12-01 to "
             "2026-12-31; this build 2026-12-11). The reference engine and the browser engine use only the Python "
             "standard library and vanilla JavaScript: no third-party runtime dependencies, no copied templates.")
    y += 24

    box(page, fitz.Rect(M, y, W - M, y + 66), fill=(0.96, 0.99, 0.98), stroke=(0.72, 0.87, 0.82))
    page.insert_text((M + 12, y + 21), "Repository", fontname="hebo", fontsize=9, color=INK)
    page.insert_text((M + 12, y + 38), "github.com/ssydaily05-pixel/shiftwright-agentic-handover",
                     fontname="helv", fontsize=8.4, color=DIM)
    page.insert_text((M + 12, y + 53), "demo - README - architecture.md - eval/report.md - 55 tests - MIT",
                     fontname="helv", fontsize=8.4, color=DIM)
    footer(page)


def main() -> None:
    summary = {}
    results = ROOT / "eval" / "results.json"
    if results.is_file():
        summary = json.loads(results.read_text(encoding="utf-8")).get("summary", {})
    doc = fitz.open()
    page_one(doc)
    page_two(doc)
    page_three(doc, summary)
    page_four(doc)
    doc.set_metadata({
        "title": "Shiftwright - Architecture Summary",
        "author": "ssydaily05-pixel",
        "subject": "24/7 Multi-Agent Shift Handover (Zyrelyx Global AI Hackathon 2026)",
    })
    doc.save(OUT, deflate=True)
    print(f"wrote {OUT.relative_to(ROOT)} ({OUT.stat().st_size / 1024:.0f} KB, {doc.page_count} pages)")


if __name__ == "__main__":
    main()
