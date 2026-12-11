# Architecture

> Shiftwright turns one shift's operational records into a handover document that can be
> checked. This document describes the moving parts, the contracts between them, the failure
> paths, and why the design looks the way it does.

## 1. Scope

**In scope:** a single shift of one site (convenience store, logistics dock, small ward), given
five artefacts — shift log (CSV), ticket queue, device alerts, inventory snapshot, and a shift
metadata file. Output: one structured handover document plus a full execution trace.

**Out of scope:** multi-site scheduling, payroll, real POS integration, outbound messaging to
third parties. Delivery is a mocked, human-gated tool (`send_handover`).

**Non-goal that shapes everything else:** a fluent document. A handover that reads well but
states a wrong number is worse than no handover, because the next shift acts on it.

## 2. System overview

```
          artefacts (5 files)
                  │
          ┌───────▼────────┐   read_* tools (audited, budgeted)
          │   Collector    │── normalises, rejects bad rows, records integrity
          └───────┬────────┘
                  │ ShiftContext (events, tickets, alerts, inventory, evidence index)
          ┌───────▼────────┐   reconcile_cash · reconcile_stock · scan_tickets · scan_alerts
          │   Detector     │── 15-rule catalogue → findings {kind,target,severity,evidence}
          └───────┬────────┘
                  │ findings + facts
          ┌───────▼────────┐   narrative provider (template | LLM) for prose only
          │    Writer      │── handover {summary, actions, open_items, checklist, unknowns}
          └───────┬────────┘
                  │ handover
          ┌───────▼────────┐   recomputes everything through the tool layer
          │   Verifier     │── claims {pass | downgraded | fail} + verdict
          └───────┬────────┘
      fail ───────┤ once: rewrite with feedback (max 1)
                  │ twice / data gap: escalate, mark UNVERIFIED
          ┌───────▼────────┐
          │  Orchestrator  │  trace of every step · budgets · circuit breaker · refusal
          └───────┬────────┘
                  │
          handover + trace  →  demo / API / (future) D1 store
```

Everything the agents do is mediated by `shiftwright/tools.py`. No agent touches files or the
network directly; that is what makes budgets, retries and the audit trail possible.

## 3. Agent contracts

| Agent | Reads | Writes | May fail how | Recovery |
|---|---|---|---|---|
| Collector | `read_shift_log`, `read_tickets`, `read_alerts`, `read_inventory` | `ShiftContext`, `integrity` | a missing log, unparsable columns | missing log ⇒ **refuse**; other artefacts ⇒ degrade (gap recorded) |
| Detector | reconciliation + scan tools, `detect_discrepancies` | `list[Discrepancy]` | a tool failure | rules are pure functions of the context, so detection continues; warnings recorded |
| Writer | findings, facts, `check_checklist`, `send_handover` | handover document | provider failure, delivery blocked | template fallback; delivery gate stays closed |
| Verifier | all reconciliation tools, `detect_discrepancies` | `Verification` | a tool failure | it cannot verify ⇒ claim `fail` (conservative) |
| Orchestrator | — | trace, escalation record | tool budget, circuit open | escalate with reason, never a silent partial |

The writer is the only agent that may see model output. Even then, its document is a *proposal*:
the verifier decides whether it exists.

## 4. Discrepancy catalogue

| Rule | Kind | What it compares | Severity |
|---|---|---|---|
| R-CASH-01 | `CASH_VARIANCE` | opening + cash sales − cash refunds − payouts − drops vs counted | tiered by size, tolerance 5,000 KRW |
| R-CASH-02 | `UNMATCHED_PAYOUT` | payout without a voucher reference | medium |
| R-CASH-03 | `NEGATIVE_CASH` | computed drawer balance < 0 | high |
| R-STOCK-01 | `STOCK_VARIANCE` | per-SKU opening + received − sold + refunded − waste vs counted | tiered by units and value at risk |
| R-STOCK-02 | `NEGATIVE_STOCK` | computed stock < 0 (missing receipt) | high |
| R-DELIV-01 | `SUPPLIER_SHORTAGE` | purchase order quantity vs received | high |
| R-DELIV-02 | `CONTRADICTION` | delivery booked against no purchase order | medium |
| R-TICKET-01 | `UNRESOLVED_CRITICAL` | critical/high ticket open at shift end | critical/high |
| R-TICKET-02 | `HANDOVER_OMISSION` | carried-over ticket with no contact this shift | high/medium |
| R-TICKET-03 | `CONTRADICTION` | ticket closed with an empty resolution note | medium |
| R-ALERT-01 | `ALERT_UNACKNOWLEDGED` | warning-or-worse alert with no acknowledgement event | critical/high |
| R-LOG-01 | `DUPLICATE_ENTRY` | same transaction id booked twice | medium |
| R-LOG-02 | `TIMESTAMP_ANOMALY` | event outside the shift window | medium (money events) / low |
| R-LOG-03 | `CONTRADICTION` | log says resolved, ticket still open | high |
| R-CHECK-01 | `MISSING_STEP` | cash count, cash drop (above threshold), temperature log (when a fridge alarm fired), signature | high/medium |

Rules return `metrics` alongside prose, so the verifier can compare numbers rather than parse
sentences. A finding is identified by `(kind, target)` — ticket id, SKU, PO id, evidence row,
or a synthetic target such as `cash` — which is what makes precision/recall measurable and
omission detectable.

## 5. Guardrails

| Guardrail | Implementation | Why |
|---|---|---|
| Structured outputs | every agent returns dataclasses / dicts with a fixed schema; `contextlib`-free validation in the writer and verifier | a missing field is an error, not a silent empty string |
| Tool budget | `ToolRuntime(budget_calls=120, budget_tokens=60_000)`; exceeding it raises and the run escalates | a looping agent cannot cost a store a night of API spend |
| Retries | per-tool, max 2 retries, only for `retryable` failures | transient POS/API blips should not fail a handover |
| Circuit breaker | 3 consecutive failures of one tool opens it; further calls raise `CircuitOpen` | a dead alert feed should degrade the run once, not 400 times |
| Cooperative timeout | per-call `timeout_ms` checked after the handler returns; network adapters honour it while running | keeps the loop bounded without threads |
| Fault injection | `meta.faults.tools` makes failures reproducible in the evaluation | failure paths are tested, not demonstrated by hand |
| Human gate | `send_handover` blocked unless `allow_external=True`; a verifier claim fails if anything was sent | the system never speaks to a third party on its own |
| Refusal | `InsufficientInput` ⇒ status `refused`, one trace step, explicit reason | the one behaviour a manager must be able to trust |
| Determinism | no randomness, no clock dependence in decisions; template provider by default | `python3 -m shiftwright eval` reproduces the published numbers |

## 6. Verification

The verifier produces 15–40 claims per run. Claim kinds:

| Kind | Subject examples | Passes when |
|---|---|---|
| `numeric` | `summary.expected_cash`, `action.A1.delta` | equals the value recomputed by the tool layer |
| `citation` | `action.A2`, `disc.ALERT_UNACKNOWLEDGED.AL-2210` | every evidence id exists in the context index |
| `coverage` | `ALERT_UNACKNOWLEDGED:AL-2210`, `open_item:T-1180` | high/critical findings appear in the document *and* in an action; inherited high tickets are listed |
| `consistency` | `checklist`, `unknown_as_fact`, `delivery_gate` | the document does not claim a completion or a number the data cannot support |

Three statuses:

* **pass** — supported by recomputation.
* **downgraded** — the data needed to check it does not exist *and* the document says so
  (`unknowns`). The reader sees `확인 불가`, never a number presented as fact.
* **fail** — unsupported number, missing evidence id, omitted high-risk finding, dishonest
  checklist, or an unauthorised send.

Verdict: `pass` (0 fails) → deliver; `needs_rewrite` (attempt 1) → writer rewrites with the
failing claims as feedback; `escalate` (attempt 2, or a data gap) → document marked
`UNVERIFIED`, escalation opened to the duty manager.

The verifier deliberately re-runs `detect_discrepancies` instead of consuming the detector's
result object. That is the only way a dropped finding can be caught — and scenario S21 exists
to prove it is.

## 7. Trace schema

One trace per run; the demo, the tests and the eval all read this structure.

```json
{
  "run_id": "run-4efb99ed7a",
  "scenario_id": "S15",
  "status": "ok",
  "elapsed_ms": 2.1,
  "metrics": {"steps": 6, "tool_calls": 9, "tokens": 1288, "writer_attempts": 1, "open_circuits": []},
  "steps": [
    {"seq": 2, "agent": "collector", "action": "collect", "status": "ok",
     "detail": "22개 이벤트 · 티켓 0 · 경보 1", "ms": 5.4, "tokens": 666,
     "tool_calls": [{"name": "read_shift_log", "ok": true, "attempts": 1, "ms": 0.2,
                     "result_digest": "3312B/04821937", "preview": "{\"csv\": \"...\"}"}],
     "data": {"events": 22, "rejected_rows": 0, "tickets": 0, "alerts": 1}},
    {"seq": 3, "agent": "detector", "action": "detect", "status": "ok",
     "detail": "불일치 2건 (P0 1 / P1 1 / P2 0 / P3 0)", "data": {"findings": ["..."]}}
  ],
  "result": {"handover": {"...": "..."}, "verification": {"...": "..."}, "discrepancies": ["..."]}
}
```

`status` is one of `ok`, `escalated`, `refused`. Step status adds `degraded` and `failed`.

## 8. Evaluation methodology

* 26 scenarios, each built as **baseline + injected faults**; the ground truth is the injected
  fault list, never the detector output.
* Matching is exact on `(kind, target)`; severity is scored separately.
* Clean scenarios measure false alarms, which matter more than recall in this domain.
* Adversarial scenarios corrupt the writer (fabricated number, dropped finding, fake citation,
  persistent omission) and measure whether the verifier catches them before a human reads the
  document.
* Resilience scenarios break tools; a refusal probe removes the shift log entirely.
* Cost is measured as tool calls, estimated tokens (chars/4) and wall-clock latency of the
  deterministic engine.

**Threats to validity.** The rules and the dataset were developed together, so precision/recall
of 1.000 measures rule coverage over this dataset, not generalisation. The dataset is
synthetic. Severity thresholds are policy choices, not measured operator behaviour. A real
deployment needs a labelled week from the site and a re-measured baseline; the harness is
built so that swapping `data/scenarios/` and re-running is all that is required.

## 9. Deployment

* **Demo / judge path:** `docs/` is a static site (GitHub Pages). The browser engine is a port
  of the Python engine, kept honest by `tests/test_js_parity.py` (26/26 identical findings,
  status, verdict, attempts). No server, no key, no cost.
* **API path:** `python3 -m shiftwright serve` exposes `GET /api/scenarios`, `POST /api/run`,
  `GET /api/scenario/<id>`. Deployable on any Python host (Render/Fly/Cloud Run free tier).
* **Edge path (not shipped):** the same engine fits Cloudflare Workers + D1 — `runs`,
  `discrepancies`, `handovers` tables; the tool layer would call D1 instead of CSV files. The
  domain model and trace schema were designed for that move; only the storage adapter changes.

## 10. Privacy and safety

* No personal data is processed: the dataset uses staff first names only, no customers.
* The system never sends anything outbound by itself; the delivery tool is gated and audited.
* A handover that cannot be verified is labelled as such, in the document header, so the reader
  knows the difference between "verified" and "best effort".
* Refusal is a first-class outcome: with no shift log, there is no document.

## 11. Build window and attribution

All first-party code, prompts and data in this repository were written during the Zyrelyx
submission window (2026-12-01 → 2026-12-31; this build: 2026-12-11). The reference engine and
the browser engine use only the Python standard library and vanilla JavaScript — no third-party
runtime dependencies, no copied templates. Development tooling used for verification
(`playwright` for the headless screenshot run) is not part of the shipped system.
