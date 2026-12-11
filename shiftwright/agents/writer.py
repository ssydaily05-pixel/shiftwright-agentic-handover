"""Handover writer agent.

Builds the structured handover document from tool facts.  Every number it
states comes from ``calc``; every claim carries an evidence id.  The writer is
the only agent that may talk to a narrative provider, and the only agent whose
output is checked line by line before it can leave the building.

The scenario file may inject writer faults (a fabricated number, a dropped
critical finding, a citation that does not exist).  Those faults are exactly the
failure modes the verifier exists for, and the evaluation measures whether the
loop catches them.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from .. import calc
from ..model import Discrepancy, SEVERITY_ORDER, ShiftContext, ToolError
from ..provider import NarrativeProvider
from ..tools import ToolRuntime


class WriterAgent:
    name = "writer"

    def __init__(self, provider: NarrativeProvider):
        self.provider = provider

    # -- public --------------------------------------------------------
    def run(
        self,
        ctx: ShiftContext,
        findings: list[Discrepancy],
        runtime: ToolRuntime,
        attempt: int = 1,
        feedback: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        facts = canonical_facts(ctx)
        totals = calc.sales_totals(ctx)
        ledger = calc.cash_ledger(ctx)

        document: dict[str, Any] = {
            "headline": self.provider.headline(ctx, findings),
            "shift": {
                "site": ctx.meta.get("site", {}).get("name", ""),
                "shift_id": ctx.meta.get("shift", {}).get("id", ""),
                "window": f"{ctx.window_start:%m-%d %H:%M} → {ctx.window_end:%m-%d %H:%M}",
                "operator": ctx.meta.get("shift", {}).get("operator", ""),
                "incoming": ctx.meta.get("shift", {}).get("incoming", ""),
            },
            "summary": {
                "gross_sales": totals["gross_sales"],
                "cash_sales": totals["cash_sales"],
                "card_sales": totals["card_sales"],
                "cash_refunds": totals["cash_refunds"],
                "transactions": totals["transactions"],
                "items_sold": totals["items_sold"],
                "opening_cash": ledger["opening_cash"],
                "expected_cash": ledger["expected_cash"],
                "counted_cash": ledger["counted_cash"],
                "delta": ledger["delta"],
                "payouts": ledger["payouts"],
                "cash_drops": ledger["cash_drops"],
            },
            "priority_actions": self._actions(ctx, findings),
            "open_items": self._open_items(ctx),
            "discrepancies": [
                {
                    "kind": d.kind,
                    "target": d.target,
                    "severity": d.severity,
                    "detail": d.detail,
                    "evidence": [e for e in d.evidence if e in ctx.evidence],
                }
                for d in findings
            ],
            "checklist": self._checklist(runtime),
            "unknowns": self._unknowns(ctx),
            "next_shift_briefing": self._briefing(ctx, findings, ledger),
            "confidence": self._confidence(ctx, findings),
            "meta": {
                "attempt": attempt,
                "provider": getattr(self.provider, "name", "unknown"),
                "faults_applied": [],
                "feedback_addressed": [f.get("subject", "") for f in (feedback or [])],
            },
        }

        faults = (ctx.faults.get("writer") or [])
        if attempt == 1:
            for fault in faults:
                self._apply_fault(document, fault, ctx)
        else:
            for fault in faults:
                if fault.get("persist"):
                    self._apply_fault(document, fault, ctx)

        document["delivery"] = self._deliver(document, runtime)
        return document

    # -- actions -------------------------------------------------------
    def _actions(self, ctx: ShiftContext, findings: list[Discrepancy]) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        ordered = sorted(findings, key=lambda d: (SEVERITY_ORDER[d.severity], d.kind, d.target))
        for index, finding in enumerate(ordered[:8], start=1):
            play = self.provider.action(ctx, finding)
            offset = int(play.get("due_offset_h", "2") or 2)
            due = ctx.window_end + timedelta(hours=offset)
            actions.append(
                {
                    "id": f"A{index}",
                    "priority": play.get("priority", "P2"),
                    "title": play.get("title", ""),
                    "why": play.get("why", finding.detail),
                    "runbook": play.get("runbook", ""),
                    "owner": play.get("owner", "차기 근무 매니저"),
                    "due": due.strftime("%Y-%m-%dT%H:%M"),
                    "target": {"kind": finding.kind, "target": finding.target},
                    "evidence": [e for e in finding.evidence if e in ctx.evidence],
                    "facts": action_facts(finding),
                }
            )
        return actions

    def _open_items(self, ctx: ShiftContext) -> list[dict[str, Any]]:
        items = []
        for ticket in ctx.tickets_open():
            items.append(
                {
                    "ticket": ticket.tid,
                    "priority": ticket.priority,
                    "status": ticket.status,
                    "summary": ticket.summary,
                    "owner": ticket.owner,
                    "evidence": [f"ticket:{ticket.tid}"],
                }
            )
        return items

    def _checklist(self, runtime: ToolRuntime) -> dict[str, Any]:
        try:
            return runtime.call("check_checklist")
        except ToolError as exc:
            return {"items": [], "complete": None, "error": exc.message}

    def _unknowns(self, ctx: ShiftContext) -> list[str]:
        unknowns: list[str] = []
        ledger = calc.cash_ledger(ctx)
        if ledger["counted_cash"] is None:
            unknowns.append("현금 실사 기록이 없어 마감 잔액 차액을 확인할 수 없음")
        if ctx.integrity.get("rejected"):
            unknowns.append(f"로그 {len(ctx.integrity['rejected'])}행을 판독하지 못함")
        if ctx.integrity.get("duplicate_event_ids"):
            unknowns.append("중복 이벤트 id: " + ", ".join(ctx.integrity["duplicate_event_ids"]))
        for gap in ctx.integrity.get("tool_gaps", []):
            unknowns.append(f"데이터 결손 — {gap}")
        if ctx.integrity.get("unknown_skus"):
            unknowns.append("재고 목록에 없는 SKU: " + ", ".join(ctx.integrity["unknown_skus"]))
        return unknowns

    def _briefing(self, ctx: ShiftContext, findings: list[Discrepancy], ledger: dict[str, Any]) -> list[str]:
        lines: list[str] = []
        critical = [f for f in findings if f.severity == "critical"]
        high = [f for f in findings if f.severity == "high"]
        if critical:
            lines.append(f"P0 {len(critical)}건: " + ", ".join(f.detail for f in critical[:2]))
        if high:
            lines.append(f"P1 {len(high)}건 — 개점 전 확인 필요")
        if ledger["counted_cash"] is not None:
            lines.append(
                f"현금 계산 {calc.fmt_krw(ledger['expected_cash'])}, 계수 {calc.fmt_krw(ledger['counted_cash'])}"
            )
        if not findings:
            lines.append("특이사항 없음 — 일상 인수인계로 종료")
        return lines

    def _confidence(self, ctx: ShiftContext, findings: list[Discrepancy]) -> str:
        if ctx.integrity.get("tool_gaps") or calc.cash_ledger(ctx)["counted_cash"] is None:
            return "low"
        if any(f.severity == "critical" for f in findings):
            return "medium"
        return "high"

    # -- delivery ------------------------------------------------------
    def _deliver(self, document: dict[str, Any], runtime: ToolRuntime) -> dict[str, Any]:
        try:
            return runtime.call(
                "send_handover",
                channel="store-board",
                payload={"headline": document["headline"], "actions": len(document["priority_actions"])},
            )
        except ToolError as exc:
            return {"status": "failed", "reason": exc.message}

    # -- fault injection ----------------------------------------------
    def _apply_fault(self, document: dict[str, Any], fault: dict[str, Any], ctx: ShiftContext) -> None:
        kind = fault.get("type", "")
        applied = document["meta"]["faults_applied"]
        if kind == "fabricate_number":
            field = fault.get("field", "expected_cash")
            offset = int(fault.get("offset", 50_000))
            if field in document["summary"] and document["summary"][field] is not None:
                document["summary"][field] = int(document["summary"][field]) + offset
                applied.append(f"fabricated {field} ({offset:+d})")
        elif kind == "omit_finding":
            target_kind = fault.get("kind", "ALERT_UNACKNOWLEDGED")
            document["discrepancies"] = [d for d in document["discrepancies"] if d["kind"] != target_kind]
            document["priority_actions"] = [
                a for a in document["priority_actions"] if a["target"]["kind"] != target_kind
            ]
            applied.append(f"omitted finding {target_kind}")
        elif kind == "bad_citation":
            if document["priority_actions"]:
                document["priority_actions"][0]["evidence"] = list(
                    document["priority_actions"][0]["evidence"]
                ) + ["evt-9999"]
                applied.append("added non-existent evidence evt-9999")
        elif kind == "drop_open_items":
            document["open_items"] = []
            applied.append("dropped open_items")
        elif kind == "fabricate_stock":
            for action in document["priority_actions"]:
                for key in list(action["facts"]):
                    if key.startswith("delta:"):
                        action["facts"][key] = int(action["facts"][key]) + int(fault.get("offset", 3))
                        applied.append(f"fabricated {key}")
                        break


def canonical_facts(ctx: ShiftContext) -> dict[str, Any]:
    """The full set of numbers any claim may use."""
    totals = calc.sales_totals(ctx)
    ledger = calc.cash_ledger(ctx)
    facts: dict[str, Any] = {
        "gross_sales": totals["gross_sales"],
        "cash_sales": totals["cash_sales"],
        "card_sales": totals["card_sales"],
        "cash_refunds": totals["cash_refunds"],
        "transactions": totals["transactions"],
        "items_sold": totals["items_sold"],
        "opening_cash": ledger["opening_cash"],
        "expected_cash": ledger["expected_cash"],
        "counted_cash": ledger["counted_cash"],
        "delta": ledger["delta"],
        "payouts": ledger["payouts"],
        "cash_drops": ledger["cash_drops"],
    }
    for row in calc.stock_ledger(ctx):
        facts[f"delta:{row['sku']}"] = row["delta"]
    for row in calc.delivery_ledger(ctx):
        facts[f"short:{row['po']}"] = row["short"]
    return facts


def action_facts(finding: Discrepancy) -> dict[str, Any]:
    """Which numbers this action is allowed to quote."""
    if finding.kind == "CASH_VARIANCE":
        return {
            "delta": finding.metrics.get("delta"),
            "expected_cash": finding.metrics.get("expected_cash"),
            "counted_cash": finding.metrics.get("counted_cash"),
        }
    if finding.kind == "STOCK_VARIANCE":
        return {f"delta:{finding.target}": finding.metrics.get("delta")}
    if finding.kind == "SUPPLIER_SHORTAGE":
        return {f"short:{finding.target}": finding.metrics.get("short")}
    return {}
