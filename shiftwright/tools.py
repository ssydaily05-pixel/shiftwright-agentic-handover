"""Tool layer: every side-effectful or expensive capability the agents may use.

The registry is what makes the orchestrator's guardrails real:

* a hard **call budget** per run (a runaway agent cannot loop forever),
* **retries with backoff** for transient failures, bounded per tool,
* a **circuit breaker** that opens after N consecutive failures of one tool,
* a **cooperative timeout** per call (adapters doing network I/O honour it),
* **fault injection** driven by the scenario file, so failure paths are
  reproducible in the evaluation instead of only demonstrated by hand,
* an audit record of every call (name, arguments, latency, outcome) that ends
  up in the run trace.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from . import calc, rules
from .model import CircuitOpen, ShiftContext, ToolError

MAX_RETRIES = 2
CIRCUIT_THRESHOLD = 3
PREVIEW_CHARS = 220


@dataclass
class ToolSpec:
    name: str
    description: str
    handler: Callable[..., dict[str, Any]]
    timeout_ms: int = 800
    retryable: bool = True


@dataclass
class ToolRecord:
    name: str
    args: dict[str, Any]
    ok: bool
    attempts: int
    ms: float
    tokens: int
    result_digest: str = ""
    error: str = ""
    preview: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "args": self.args,
            "ok": self.ok,
            "attempts": self.attempts,
            "ms": round(self.ms, 1),
            "tokens": self.tokens,
            "result_digest": self.result_digest,
            "error": self.error,
            "preview": self.preview,
        }


def _digest(payload: Any) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return f"{len(blob)}B/{abs(hash(blob)) % 10**8:08d}"


def estimate_tokens(payload: Any) -> int:
    """Rough, deterministic token estimate (~4 chars per token)."""
    return max(1, len(json.dumps(payload, ensure_ascii=False, default=str)) // 4)


def _preview(payload: Any) -> str:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    return text if len(text) <= PREVIEW_CHARS else text[: PREVIEW_CHARS - 1] + "…"


class ToolRuntime:
    """Per-run tool runtime with budget, retries, breaker and fault injection."""

    def __init__(
        self,
        meta: dict[str, Any],
        raw: Optional[dict[str, Any]] = None,
        budget_calls: int = 120,
        budget_tokens: int = 60_000,
        max_retries: int = MAX_RETRIES,
        circuit_threshold: int = CIRCUIT_THRESHOLD,
        allow_external: bool = False,
        clock: Callable[[], float] = time.perf_counter,
    ):
        self.meta = meta
        self.raw = raw or {}
        self.ctx: Optional[ShiftContext] = None
        self.budget_calls = budget_calls
        self.budget_tokens = budget_tokens
        self.max_retries = max_retries
        self.circuit_threshold = circuit_threshold
        self.allow_external = allow_external
        self.clock = clock
        self.specs: dict[str, ToolSpec] = {}
        self.records: list[ToolRecord] = []
        self.calls = 0
        self.tokens = 0
        self.failures: dict[str, int] = {}
        self.open_circuits: set[str] = set()
        self.injected: dict[str, int] = {}
        self._mark = 0
        for name, spec in ((meta.get("faults") or {}).get("tools") or {}).items():
            if isinstance(spec, dict):
                self.injected[name] = int(spec.get("fail_times", 1))
            elif isinstance(spec, int):
                self.injected[name] = spec
            else:
                self.injected[name] = 10**6

    # -- registration --------------------------------------------------
    def register(self, spec: ToolSpec) -> None:
        self.specs[spec.name] = spec

    @property
    def remaining_calls(self) -> int:
        return max(0, self.budget_calls - self.calls)

    @property
    def remaining_tokens(self) -> int:
        return max(0, self.budget_tokens - self.tokens)

    def records_since(self, mark: int) -> list[ToolRecord]:
        return self.records[mark:]

    @property
    def mark(self) -> int:
        return len(self.records)

    def audit(self) -> list[dict[str, Any]]:
        return [r.to_dict() for r in self.records]

    # -- invocation ----------------------------------------------------
    def call(self, name: str, **args: Any) -> dict[str, Any]:
        spec = self.specs.get(name)
        if spec is None:
            raise ToolError(name, "unknown tool", retryable=False)
        if name in self.open_circuits:
            raise CircuitOpen(name)
        if self.calls >= self.budget_calls:
            raise ToolError(name, "tool call budget exhausted", retryable=False)
        if self.tokens >= self.budget_tokens:
            raise ToolError(name, "token budget exhausted", retryable=False)

        started = self.clock()
        attempts = 0
        last_error = ""
        result: dict[str, Any] = {}
        ok = False
        while attempts <= self.max_retries:
            attempts += 1
            self.calls += 1
            try:
                pending = self.injected.get(name, 0)
                if pending > 0:
                    self.injected[name] = pending - 1
                    raise ToolError(name, "injected transient failure", retryable=True)
                result = spec.handler(**args)
                elapsed_ms = (self.clock() - started) * 1000
                if elapsed_ms > spec.timeout_ms:
                    raise ToolError(name, f"timeout after {elapsed_ms:.0f}ms", retryable=True)
                ok = True
                self.failures[name] = 0
                break
            except ToolError as exc:
                last_error = exc.message
                self.failures[name] = self.failures.get(name, 0) + 1
                breaker_tripped = self.failures[name] >= self.circuit_threshold
                if breaker_tripped:
                    self.open_circuits.add(name)
                if not exc.retryable or breaker_tripped or attempts > self.max_retries:
                    break
                time.sleep(0)  # cooperative backoff point
            except (KeyError, ValueError, TypeError) as exc:  # handler bug or bad data
                last_error = f"{type(exc).__name__}: {exc}"
                self.failures[name] = self.failures.get(name, 0) + 1
                break

        ms = (self.clock() - started) * 1000
        tokens = estimate_tokens(result) if ok else estimate_tokens({"error": last_error})
        self.tokens += tokens
        self.records.append(
            ToolRecord(
                name=name,
                args=args,
                ok=ok,
                attempts=attempts,
                ms=ms,
                tokens=tokens,
                result_digest=_digest(result) if ok else "",
                error=last_error,
                preview=_preview(result) if ok else last_error,
            )
        )
        if not ok:
            raise ToolError(name, last_error or "tool failed", retryable=False)
        return result

    # -- convenience ---------------------------------------------------
    def require_ctx(self, name: str) -> ShiftContext:
        if self.ctx is None:
            raise ToolError(name, "shift context not ready", retryable=False)
        return self.ctx


def build_runtime(
    meta: dict[str, Any],
    raw: Optional[dict[str, Any]] = None,
    **kwargs: Any,
) -> ToolRuntime:
    runtime = ToolRuntime(meta, raw, **kwargs)

    def read_shift_log() -> dict[str, Any]:
        payload = runtime.raw.get("log")
        if payload is None:
            raise ToolError("read_shift_log", "shift log not provided", retryable=False)
        return {"csv": payload, "bytes": len(payload.encode())}

    def read_tickets() -> dict[str, Any]:
        payload = runtime.raw.get("tickets")
        if payload is None:
            raise ToolError("read_tickets", "ticket queue not provided", retryable=False)
        return {"payload": payload, "count": len(payload.get("tickets", []))}

    def read_alerts() -> dict[str, Any]:
        payload = runtime.raw.get("alerts")
        if payload is None:
            raise ToolError("read_alerts", "alert feed not provided", retryable=False)
        return {"payload": payload, "count": len(payload.get("alerts", []))}

    def read_inventory() -> dict[str, Any]:
        payload = runtime.raw.get("inventory")
        if payload is None:
            raise ToolError("read_inventory", "inventory snapshot not provided", retryable=False)
        return {"payload": payload, "counted": "counted" in payload}

    def sales_summary() -> dict[str, Any]:
        return calc.sales_totals(runtime.require_ctx("sales_summary"))

    def reconcile_cash() -> dict[str, Any]:
        return calc.cash_ledger(runtime.require_ctx("reconcile_cash"))

    def reconcile_stock() -> dict[str, Any]:
        rows = calc.stock_ledger(runtime.require_ctx("reconcile_stock"))
        return {"skus": len(rows), "variances": [r for r in rows if r["delta"]]}

    def scan_tickets() -> dict[str, Any]:
        return {"open": calc.open_tickets(runtime.require_ctx("scan_tickets"))}

    def delivery_status() -> dict[str, Any]:
        return {"pos": calc.delivery_ledger(runtime.require_ctx("delivery_status"))}

    def scan_alerts() -> dict[str, Any]:
        return {"alerts": calc.unacked_alerts(runtime.require_ctx("scan_alerts"))}

    def check_checklist() -> dict[str, Any]:
        ctx = runtime.require_ctx("check_checklist")
        ledger = calc.cash_ledger(ctx)
        temp_alerts = [a for a in ctx.alerts if a.kind in ("fridge_temp", "temperature")]
        items = [
            {"item": "cash_count", "done": ledger["counted_cash"] is not None, "required": True},
            {"item": "cash_drop", "done": bool(ledger["drop_events"]),
             "required": ledger["cash_sales"] >= rules.CASH_DROP_THRESHOLD},
            {"item": "temp_log", "done": any(e.type == "temp_log" for e in ctx.events),
             "required": bool(temp_alerts)},
            {"item": "signature", "done": any(e.type == "signature" for e in ctx.events), "required": True},
        ]
        missing = [i["item"] for i in items if i["required"] and not i["done"]]
        return {"items": items, "complete": not missing, "missing": missing}

    def detect_discrepancies() -> dict[str, Any]:
        found = rules.detect(runtime.require_ctx("detect_discrepancies"))
        return {"count": len(found), "findings": [d.to_dict() for d in found]}

    def propose_purchase_order(sku: str = "", qty: int = 0) -> dict[str, Any]:
        ctx = runtime.require_ctx("propose_purchase_order")
        name = (ctx.inventory.get("skus") or {}).get(sku, sku)
        return {
            "draft_po": f"PO-DRAFT-{abs(hash(sku)) % 9000 + 1000}",
            "sku": sku,
            "name": name,
            "qty": qty,
            "status": "draft",
            "note": "requires manager approval",
        }

    def send_handover(channel: str = "store-board", payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if not runtime.allow_external:
            return {
                "status": "blocked",
                "channel": channel,
                "reason": "external delivery disabled — handover queued for human approval",
            }
        return {"status": "sent", "channel": channel, "bytes": len(json.dumps(payload or {}, default=str))}

    def escalate_to_human(reason: str = "", severity: str = "high") -> dict[str, Any]:
        return {
            "status": "queued",
            "ticket": f"ESC-{abs(hash(reason)) % 9000 + 1000}",
            "severity": severity,
            "channel": "duty-manager",
        }

    specs = [
        ToolSpec("read_shift_log", "Read the raw shift log", read_shift_log, retryable=False),
        ToolSpec("read_tickets", "Read the ticket queue", read_tickets),
        ToolSpec("read_alerts", "Read device alerts", read_alerts),
        ToolSpec("read_inventory", "Read opening/counted stock and purchase orders", read_inventory),
        ToolSpec("sales_summary", "Recompute sales totals", sales_summary),
        ToolSpec("reconcile_cash", "Recompute the drawer ledger", reconcile_cash),
        ToolSpec("reconcile_stock", "Recompute per-SKU stock", reconcile_stock),
        ToolSpec("delivery_status", "Compare purchase orders with receipts", delivery_status),
        ToolSpec("scan_tickets", "List open tickets with age and last touch", scan_tickets),
        ToolSpec("scan_alerts", "List alerts and acknowledgement state", scan_alerts),
        ToolSpec("check_checklist", "Evaluate closing checklist items", check_checklist),
        ToolSpec("detect_discrepancies", "Run the deterministic rule catalogue", detect_discrepancies),
        ToolSpec("propose_purchase_order", "Draft a replenishment order", propose_purchase_order),
        ToolSpec("send_handover", "Deliver the handover to the next shift (gated)", send_handover),
        ToolSpec("escalate_to_human", "Open an escalation to the duty manager", escalate_to_human),
    ]
    for spec in specs:
        runtime.register(spec)
    return runtime
