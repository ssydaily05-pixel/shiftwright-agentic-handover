# Devpost submission copy — Zyrelyx Global AI Hackathon

Paste-ready text for the draft at
`devpost.com/submit-to/32231-zyrelyx-global-ai-hackathon/manage/submissions/1345019-shiftwright-multi-agent-shift-handover-draft/project-overview`
(project name should be changed from `... (draft)` to `Shiftwright — Multi-Agent Shift Handover`).

## Project name

`Shiftwright — 24/7 Multi-Agent Shift Handover`

## Elevator pitch (≤ 200 chars)

> Four agents turn a night shift's logs, tickets and alarms into a handover document that recomputes every number from the source rows — and escalates instead of guessing.

## Built with

`python` `javascript` `multi-agent` `agent-orchestration` `tool-use` `verification` `hallucination-mitigation` `github-pages` `flask`

## Try it out

* Live demo: <https://ssydaily05-pixel.github.io/shiftwright-agentic-handover/>
* Repository: <https://github.com/ssydaily05-pixel/shiftwright-agentic-handover>
* Architecture summary: attachment `architecture-summary.pdf`

## About the project

### Inspiration

Every 24/7 operation runs on a handover: the night shift tells the morning shift what happened.
In Korean convenience stores, logistics docks and small wards that handover is a KakaoTalk
message and a paper notebook. Numbers get mistyped, items get dropped, and the item that gets
dropped becomes tomorrow's incident — a short delivery nobody claimed, a fridge alarm nobody
escalated, a ticket nobody picked up.

We did not want another assistant that *writes* a handover. We wanted one that can be **checked**.
The failure that matters is not "the model cannot write" — it is "the model writes something
plausible and wrong". So the system is built around a single rule: no number reaches the handover
unless a deterministic tool layer can produce it again from raw events.

### What it does

Shiftwright reads five artefacts from one shift — a CSV shift log, the ticket queue, device
alerts, an inventory count and shift metadata — and produces a structured handover: shift
summary, prioritised actions with owners and deadlines, inherited open items, checklist status,
and an explicit list of things it could **not** verify.

Four agents and an orchestrator:

1. **Collector** validates and normalises everything, rejecting unreadable rows instead of guessing.
2. **Detector** runs a 15-rule catalogue: cash and per-SKU stock reconciliation, negative balances
   (missing receipts), supplier shortages, unexpected deliveries, unresolved critical tickets,
   carried-over tickets nobody touched, tickets closed without a resolution note, unacknowledged
   alarms, duplicate transactions, out-of-window timestamps, missing closing steps, and
   log-vs-ticket contradictions.
3. **Writer** turns findings into the document using only tool facts, with an evidence id on every
   claim. The narrative provider (template or LLM) writes prose; it never computes a number.
4. **Verifier** does not trust the writer. It re-runs reconciliation and the rule catalogue through
   the tool layer, then checks every number, every citation, and whether any high-risk finding
   was quietly dropped. Unverifiable claims are downgraded to "not verifiable" — never printed as
   fact. A failure sends the document back once; a second failure marks it UNVERIFIED and
   escalates to the duty manager.
5. **Orchestrator** owns routing, retries, a per-run tool budget, a circuit breaker, the single
   rewrite, the escalation, and a hard refusal when the shift log is missing.

### How we built it

Python 3 standard library only — no framework, no runtime dependencies — so a judge can clone the
repo and reproduce every number in one command. The engine is split into a typed domain model,
pure reconciliation maths, a rule catalogue, a tool runtime (budgets, retries, breaker, fault
injection, audit log) and the agents. Every run emits a trace: each step, each tool call with
arguments, attempts, latency and a result digest, plus the final verdict.

The evaluation harness generates 26 synthetic shift nights as **baseline + injected faults**, and
scores the engine against the injected fault list — not against its own output. Four scenarios
make the writer lie (fabricated figure, dropped critical alarm, evidence id that never existed,
persistent omission); three break the tool layer; one removes the shift log entirely.

The demo is a static page with no server: the engine is ported to JavaScript, and a test
(`tests/test_js_parity.py`) runs all 26 scenarios through both engines and asserts identical
findings, run status, verdict and rewrite count — so "it runs in your browser" is a claim we can
check, not a demo trick.

### Challenges

* **Making omission detectable.** A verifier that reads the writer's state cannot notice a missing
  finding. Ours re-runs detection independently and diffs coverage — which is why scenario S21
  (writer deletes a critical alarm) is caught rather than politely formatted.
* **Numbers vs. prose.** We separated "what is true" (tools + rules) from "how it is said"
  (provider). Swapping in an LLM cannot change a single finding, and the verifier's arithmetic is
  never the model's.
* **Honest failure.** The easiest path — produce a document always — is the dangerous one. Refusal,
  degradation and escalation are first-class outcomes, and the document says which one happened.
* **Keeping two engines honest.** The browser port is only useful if it agrees with the reference
  implementation, so parity is a test, not a promise.

### What we measured

On the 26 bundled scenarios (deterministic provider, offline):

| Metric | Result |
|---|---|
| Detection precision / recall / F1 | 1.000 / 1.000 / 1.000 (27 matched findings) |
| Severity agreement | 1.000 |
| False alarms on 4 clean nights | 0 |
| Adversarial writer faults caught before a human sees the document | 4/4 |
| Rewrites that recovered a failing handover | 3/3 (the 4th is intentionally persistent → escalate) |
| Run-status accuracy | 26/26 |
| Refusal on a missing shift log | refused, with reason |
| Cost per run | ~18 tool calls, ~1.2k tokens, ~2 ms |

These are in-distribution numbers: the scenarios and the rule catalogue were developed together,
so 1.000 measures coverage of the catalogue over this dataset, not generalisation to a store we
have never seen. The generator, scenarios and harness are all published so the number can be
recomputed — and attacked.

### What's next

* A labelled week from one real store, to replace synthetic ground truth and re-measure the
  baseline (the harness only needs `data/scenarios/` swapped).
* A Cloudflare Workers + D1 deployment where the tool layer reads D1 instead of CSV files; the
  domain model and trace schema were shaped for that move.
* Site-specific rule packs (hospital wards need different closing steps than a convenience store).
* Optional LLM provider in the loop for narrative only, measured against the same verifier.

### Limitations we state plainly

Rule-based detection cannot find an anomaly no rule describes — the escalation path is the safety
net and the catalogue is meant to be extended per site. Delivery of the handover is a mocked,
human-gated tool. The dataset is synthetic and was written during the build window.

## Demo video (walkthrough) — shot list, ~3 minutes

1. **0:00–0:20** — Open the live demo. One sentence: "A night shift's records in, a handover that
   can be checked out." Show the scenario list (26 shifts) and the eval strip.
2. **0:20–1:00** — Run **S15 냉장고 이상 — 미확인**. Watch the pipeline: collector → detector →
   writer → verifier. Point at the trace: two findings (critical alarm unacknowledged, missing
   temperature log), the handover with a P0 action citing `alert:AL-2210`.
3. **1:00–1:40** — Open **검증** tab. Show 20 claims: numbers recomputed, evidence checked,
   coverage 2/2. Then **원본 로그** and click an evidence chip — the row highlights.
4. **1:40–2:20** — Run **S20 작성자가 현금 숫자를 지어냄**. Trace shows a second writer pass and a
   second verifier pass: "the writer's figure was 50,000 off; the verifier caught it before anyone
   read it." Show the failing claim and the rewrite.
5. **2:20–2:45** — Load **S23** and show the escalation: verification fails twice → document marked
   UNVERIFIED, duty-manager escalation. "It would rather wake a manager than lie."
6. **2:45–3:00** — Terminal: `python3 -m shiftwright eval` prints the metrics; close on the repo.

Record at 1440×900 or larger, browser zoom 100%, no other tabs. Voice-over in the submitter's own
voice (Zyrelyx does not require it, but the video must be public on YouTube).
