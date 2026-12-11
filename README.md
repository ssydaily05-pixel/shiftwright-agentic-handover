# Shiftwright — 24/7 Multi-Agent Shift Handover

**A shift handover that checks its own arithmetic.**

Shiftwright reads one overnight shift of operational records — a CSV shift log, the ticket
queue, device alerts, the stock count — and produces a structured handover document whose
every number is recomputed from the source rows before it is allowed to leave the building.
Four agents do the work; a fifth layer (the verifier) refuses to take their word for it;
an orchestrator handles retries, budgets, rewrites and escalation.

Built for the **Zyrelyx Global AI Hackathon** (build window 2026-12-01 → 2026-12-31).
Live demo: <https://ssydaily05-pixel.github.io/shiftwright-agentic-handover/>

```
             ┌───────────┐   ┌──────────┐   ┌────────┐   ┌──────────┐
  artefacts →│ Collector │ → │ Detector │ → │ Writer │ → │ Verifier │ → handover
             └───────────┘   └──────────┘   └────────┘   └────┬─────┘
                    ↑              ↑                            │ fails
                    └──── tool layer: reconcile_cash, … ───────┘
                                        orchestrator: retry · budget · rewrite once · escalate
```

## The problem, concretely

A convenience store, a logistics dock or a hospital ward at 06:00. The night shift has to
tell the morning shift what happened: the drawer is short, a delivery came short, the fridge
alarm went off, a ticket from yesterday is still open. Today that handover is a KakaoTalk
message and a paper notebook. Numbers get mistyped, items get dropped, and the item that gets
dropped is the one that becomes tomorrow's incident.

The interesting failure isn't "the model can't write" — it is "the model writes something
plausible and wrong". So the system is built around one rule: **no number reaches the handover
unless a deterministic tool layer can produce it again from raw events.**

## What is in the box

| Path | What it is |
|---|---|
| `shiftwright/` | Reference engine: agents, orchestrator, rule catalogue, tool runtime (Python 3.10+, stdlib only) |
| `docs/` | Static demo (GitHub Pages): scenario picker, animated trace, handover, verification claims, raw log |
| `docs/engine.js` | Browser port of the engine, used by the demo; parity-tested against Python |
| `data/scenarios/` | 26 synthetic shift nights: 4 clean, 5 missing-data, 5 contradictions, 5 urgent, 4 adversarial, 3 resilience |
| `eval/` | Evaluation harness → `results.json` + `report.md` |
| `tests/` | 55 tests: ingestion, maths, 15 rules, verifier properties, orchestrator control flow, JS parity, eval regression |
| `scripts/` | Scenario generator (baseline + injected faults), PDF builder, headless demo verification |
| `architecture-summary.pdf` | 4-page submission summary (Devpost *Additional info* upload) |
| `submission.md` | Paste-ready Devpost copy + video shot list |

## Quickstart

```bash
python3 -m shiftwright list                      # 26 scenarios
python3 -m shiftwright run data/scenarios/s16    # one run, human-readable
python3 -m shiftwright run data/scenarios/s20 --json   # full trace as JSON
python3 -m shiftwright eval                      # precision/recall/cost → eval/report.md
python3 -m unittest discover -s tests -t tests   # 55 tests (needs PYTHONPATH=.)
python3 -m shiftwright export --out docs         # rebuild the static demo dataset
```

No API key, no network, no dependencies. The evaluation run uses the deterministic
`TemplateProvider`, which is what makes the numbers below reproducible by a judge in one
command. An OpenAI-compatible provider (`SHIFTWRIGHT_LLM_BASE` / `_KEY` / `_MODEL`) can be
switched on for the *prose only*; the verifier still recomputes every number.

## The four agents and their contracts

| Agent | Input | Output contract | Failure behaviour |
|---|---|---|---|
| **Collector** | 5 artefacts | normalised events, tickets, alerts, inventory + integrity report | missing log ⇒ **refuse**; missing alert/ticket feed ⇒ degraded run (escalate) |
| **Detector** | context | findings `{kind, target, severity, evidence[], metrics}` | tool failures are survivable: rules are pure functions of the context |
| **Writer** | findings + facts | handover `{summary, priority_actions[], open_items[], discrepancies[], checklist, unknowns[], confidence}` | cannot state a number that `calc` did not produce; may not act without evidence |
| **Verifier** | handover + raw events | claims `{kind, subject, status: pass/fail/downgraded, reason}` + verdict `pass / needs_rewrite / escalate` | recomputes totals, citations, coverage, checklist honesty, delivery gate |
| **Orchestrator** | one scenario | trace of every step, tool call, token estimate, verdict | retry (2), rewrite (1), budget, circuit breaker, escalation, refusal |

The rule catalogue (`shiftwright/rules.py`, 15 rules) covers cash reconciliation, per-SKU stock
reconciliation, negative stock/cash (missing receipt), supplier shortage, unexpected delivery,
unresolved critical tickets, carried-over tickets with no contact, tickets closed without a
resolution note, unacknowledged alerts, duplicate transactions, out-of-window timestamps,
missing closing steps (cash count, cash drop, temperature log, signature) and log-vs-ticket
status contradictions.

## Verification is the product

| Check | What it catches | Example |
|---|---|---|
| Numeric re-derivation | fabricated or drifted figures | writer claims `expected_cash` +50,000 (S20) |
| Citation existence | evidence ids that were never in the data | `evt-9999` on an action (S22) |
| Coverage | a high/critical finding quietly dropped | alert `AL-2215` missing from the document (S21) |
| Open-item coverage | an inherited critical ticket left out | carried-over ticket not listed |
| Checklist honesty | "complete" while a closing step is missing | cash drop not done |
| Unknown-as-fact | a delta stated when the cash count never happened | S05 shows `확인 불가` instead |
| Delivery gate | sending without human approval | `send_handover` blocked by default |

Any failure sends the handover back to the writer once, with the failing claims as feedback.
A second failure — or a data gap — marks the document **UNVERIFIED** and opens an escalation
to the duty manager. Escalating costs a manager two minutes; a wrong handover costs a night.

## Evaluation (reproducible)

`python3 eval/run_eval.py` on the 26 bundled scenarios (Apple M-class laptop, Python 3.12):

| Metric | Value |
|---|---|
| Detection precision / recall / F1 | **1.000 / 1.000 / 1.000** (27 matched findings) |
| Severity agreement on matched findings | **1.000** |
| False alarms on the 4 clean nights | **0** |
| Adversarial writer faults caught by the verifier | **4/4** |
| Rewrites that recovered a failing handover | **3/3** (the 4th is intentionally persistent → escalate) |
| Run-status accuracy (ok / escalated) | **26/26** |
| Refusal on a missing shift log | **refused**, with reason |
| Cost per run | 18.3 tool calls, ~1.2k tokens, 2 ms (deterministic engine) |

**Read these honestly.** The scenarios and the rule catalogue were developed together, so 1.000
measures *coverage of the rule catalogue over the dataset it was built for*, not generalisation
to a store we have never seen. The dataset's ground truth is the list of faults injected into
each night — never the detector's output — and the generator, scenarios and eval script are all
in this repository so the number can be recomputed and attacked. What transfers is the shape:
deterministic tools, an independent verifier, and an explicit escalation path.

Adversarial cases are deliberately nasty: the writer is instructed/injected to lie (S20–S23).
Resilience cases break the tool layer (flaky ticket API, dead alert feed) and remove the shift
log entirely (refusal probe).

## Demo

![Shiftwright demo](docs/assets/01-run-browser-engine.png)

The static demo runs the whole pipeline **in the browser** (`docs/engine.js`) — no server, no
key — and can also replay the trace the Python engine actually produced for the same scenario.
The run bar always says which engine you are looking at, and `tests/test_js_parity.py` asserts
that both engines agree on findings, status, verdict and attempt count for all 26 scenarios.

| Handover | Verification | Evaluation |
|---|---|---|
| ![](docs/assets/02-handover-panel.png) | ![](docs/assets/04-verification-panel.png) | ![](docs/assets/09-evaluation.png) |

Headless verification of the demo (what produced those screenshots):

```bash
pip install playwright && python3 -m playwright install chromium
python3 scripts/verify_demo.py     # 18 checks, screenshots into docs/assets/
```

Optional HTTP adapter (same engine, for embedding):

```bash
python3 -m shiftwright serve --port 8787
curl -s -X POST localhost:8787/api/run -H 'content-type: application/json' -d '{"scenario_id":"S15"}'
```

## Design decisions worth knowing

* **Deterministic detection, model only for prose.** Detection and verification are rule code,
  so they are auditable and cheap; the narrative provider can be swapped or disabled without
  changing a single finding. Prompts live in `shiftwright/prompts/`.
* **The verifier shares the tool layer, not the writer's state.** It re-runs reconciliation and
  the rule catalogue rather than trusting the detector's result object; that is what makes
  "omitted finding" detectable.
* **Refusal over guessing.** Missing artefacts raise `InsufficientInput` and the run returns
  `refused` with the reason — the one behaviour a store manager must be able to trust.
* **Human gate on delivery.** `send_handover` is blocked unless `allow_external=True`; a verifier
  claim fails the run if anything is sent without approval.
* **Trace-first.** Every step, tool call (with arguments, attempts, latency, result digest) and
  verdict is recorded; the demo, the tests and the eval all read that same structure.

## Limitations

* Rule-based detection cannot find an anomaly no rule describes; the escalation path is the
  safety net, and the rule catalogue is meant to be extended per site.
* The dataset is synthetic (Korean convenience-store night shifts) and co-developed with the
  rules; a real deployment needs a labelled week from the store and a re-measured baseline.
* The browser engine is a port; it is kept honest by the parity test, but it is not the
  reference implementation.
* Delivery is mocked: `send_handover` writes an audit record and waits for a human.

## License

MIT — see `LICENSE`. Copyright (c) 2026 ssydaily05-pixel. The submission summary PDF is built
from the same facts as this README (`python3 scripts/make_architecture_pdf.py`), so the numbers
cannot drift.

---

### 한국어 요약

편의점·물류·병원 야간조의 교대 기록(로그·티켓·경보·재고 실사)을 읽어 **숫자를 다시 계산해 검증한**
인수인계서를 만드는 멀티에이전트 시스템입니다. 수집 → 불일치 탐지(규칙 15종) → 작성 → 검증의 4개
에이전트와, 재시도·예산·서킷브레이커·재작성·사람 이관을 담당하는 오케스트레이터로 구성됩니다. 검증자는
작성자의 숫자를 신뢰하지 않고 툴 레이어로 같은 값을 다시 계산하며, 지어낸 수치·없는 근거·누락된 고위험
항목을 잡아냅니다. 두 번 실패하거나 데이터가 결손이면 문서를 **미검증**으로 표시하고 담당자에게 넘깁니다.
