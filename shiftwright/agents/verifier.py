"""Verifier agent — the gate between the writer and the next shift.

It never trusts the writer's arithmetic and never reuses the detector's result
object: it re-runs the reconciliation and the rule catalogue through the tool
layer, then checks the handover claim by claim.

Three outcomes per claim:

* ``pass``       — the claim matches a recomputed value and cites real evidence
* ``downgraded`` — the data does not exist and the handover says so explicitly
                   (the reader sees "확인 불가", not a number)
* ``fail``       — unsupported number, missing evidence id, or an omitted
                   high/critical finding

Any ``fail`` sends the handover back to the writer once; a second failure
escalates to a human with the handover marked UNVERIFIED.
"""
from __future__ import annotations

from typing import Any

from .. import calc
from ..model import Claim, Discrepancy, SEVERITY_ORDER, ShiftContext, ToolError, Verification
from ..tools import ToolRuntime

SUMMARY_KEYS = (
    "gross_sales",
    "cash_sales",
    "card_sales",
    "cash_refunds",
    "transactions",
    "items_sold",
    "opening_cash",
    "expected_cash",
    "counted_cash",
    "delta",
    "payouts",
    "cash_drops",
)


class VerifierAgent:
    name = "verifier"

    def run(
        self,
        ctx: ShiftContext,
        handover: dict[str, Any],
        runtime: ToolRuntime,
        attempt: int = 1,
    ) -> Verification:
        result = Verification(attempt=attempt)
        claims: list[Claim] = []
        recomputed, findings, tool_notes = self._recompute(runtime)

        def add(kind: str, subject: str, status: str, reason: str, evidence: list[str] | None = None) -> None:
            claims.append(
                Claim(
                    cid=f"V{len(claims) + 1:02d}",
                    kind=kind,
                    subject=subject,
                    status=status,
                    reason=reason,
                    evidence=evidence or [],
                )
            )

        # 1. every number in the summary must equal the recomputed value
        for key in SUMMARY_KEYS:
            if key not in handover.get("summary", {}):
                continue
            stated = handover["summary"][key]
            truth = recomputed.get(key)
            if stated is None and truth is None:
                add("numeric", f"summary.{key}", "downgraded", "데이터 없음 — 확인 불가로 표기", ["cash:drawer"])
            elif stated is None:
                add("numeric", f"summary.{key}", "fail", f"값 누락 (계산값 {truth})")
            elif truth is None:
                add("numeric", f"summary.{key}", "fail", "원본에 없는 값을 단정함")
            elif int(stated) != int(truth):
                add("numeric", f"summary.{key}", "fail", f"계산값 {truth} ≠ 문서 {stated}")
            else:
                add("numeric", f"summary.{key}", "pass", f"{truth} 일치")

        # 2. per-action numbers
        for action in handover.get("priority_actions", []):
            for key, value in (action.get("facts") or {}).items():
                truth = recomputed.get(key)
                if truth is None and value is None:
                    add("numeric", f"action.{action['id']}.{key}", "downgraded", "데이터 없음 — 확인 불가로 표기")
                elif truth is None:
                    add("numeric", f"action.{action['id']}.{key}", "fail", "검증 불가한 수치를 단정함")
                elif value is None or int(value) != int(truth):
                    add("numeric", f"action.{action['id']}.{key}", "fail", f"계산값 {truth} ≠ 문서 {value}")
                else:
                    add("numeric", f"action.{action['id']}.{key}", "pass", f"{truth} 일치")

        # 3. citations must exist
        for action in handover.get("priority_actions", []):
            evidence = action.get("evidence") or []
            missing = [e for e in evidence if e not in ctx.evidence]
            if missing:
                add("citation", f"action.{action['id']}", "fail", "존재하지 않는 근거: " + ", ".join(missing), evidence)
            elif not evidence:
                add("citation", f"action.{action['id']}", "fail", "근거 없는 지시")
            else:
                add("citation", f"action.{action['id']}", "pass", f"근거 {len(evidence)}건", evidence)

        for item in handover.get("discrepancies", []):
            evidence = item.get("evidence") or []
            missing = [e for e in evidence if e not in ctx.evidence]
            subject = f"disc.{item['kind']}.{item['target']}"
            if missing:
                add("citation", subject, "fail", "존재하지 않는 근거: " + ", ".join(missing), evidence)
            else:
                add("citation", subject, "pass" if evidence else "downgraded", "근거 확인", evidence)

        # 4. coverage: high/critical findings may not be dropped
        documented = {(d["kind"], d["target"]) for d in handover.get("discrepancies", [])}
        actioned = {(a["target"]["kind"], a["target"]["target"]) for a in handover.get("priority_actions", [])}
        must_cover = [f for f in findings if f.severity in ("critical", "high")]
        covered = 0
        for finding in must_cover:
            subject = f"{finding.kind}:{finding.target}"
            if finding.key not in documented:
                add("coverage", subject, "fail", "탐지된 항목이 인수인계서에 없음", finding.evidence)
            elif finding.key not in actioned:
                add("coverage", subject, "fail", "인수인계서에 있으나 조치 항목이 없음", finding.evidence)
            else:
                covered += 1
                add("coverage", subject, "pass", "문서·조치 모두 포함", finding.evidence)

        # 5. open tickets that the next shift inherits
        documented_open = {item.get("ticket") for item in handover.get("open_items", [])}
        inherited = 0
        for row in calc.open_tickets(ctx):
            if row["priority"] not in ("critical", "high"):
                continue
            if row["ticket"] in documented_open:
                inherited += 1
                add("coverage", f"open_item:{row['ticket']}", "pass", "이월 항목 명시됨")
            else:
                add("coverage", f"open_item:{row['ticket']}", "fail", "미해결 고위험 티켓이 누락됨", [f"ticket:{row['ticket']}"])

        # 6. checklist honesty
        checklist = handover.get("checklist") or {}
        missing_steps = [f for f in findings if f.kind == "MISSING_STEP"]
        if checklist.get("complete") is True and missing_steps:
            add("consistency", "checklist", "fail", "누락된 마감 절차가 있는데 체크리스트를 완료로 표기")
        elif checklist.get("complete") is False:
            add("consistency", "checklist", "pass", "미완료 절차를 그대로 표기")
        else:
            add("consistency", "checklist", "downgraded" if checklist.get("complete") is None else "pass", "체크리스트 상태")

        # 7. a number stated where the source data is missing
        if recomputed.get("counted_cash") is None:
            if handover.get("summary", {}).get("delta") is not None:
                add("consistency", "unknown_as_fact", "fail", "현금 실사가 없는데 차액을 단정함")
            elif any("현금" in u for u in handover.get("unknowns", [])):
                add("consistency", "unknown_as_fact", "pass", "차액을 확인 불가로 표기")
            else:
                add("consistency", "unknown_as_fact", "fail", "차액 미확인 사실을 문서에 남기지 않음")

        # 8. delivery gate
        delivery = handover.get("delivery") or {}
        if delivery.get("status") == "blocked":
            add("consistency", "delivery_gate", "pass", "외부 전송은 사람 승인 대기로 차단됨")
        elif delivery.get("status") == "sent":
            add("consistency", "delivery_gate", "fail", "승인 없이 외부 전송됨")

        result.claims = claims
        result.coverage = {
            "must_cover": len(must_cover),
            "covered": covered,
            "inherited_open_items": inherited,
            "documented_findings": len(documented),
            "tool_notes": tool_notes,
        }
        fails = len(result.failures)
        if fails == 0:
            result.verdict = "pass"
        elif attempt == 1:
            result.verdict = "needs_rewrite"
        else:
            result.verdict = "escalate"
        return result

    # -- independent recomputation ------------------------------------
    def _recompute(self, runtime: ToolRuntime) -> tuple[dict[str, Any], list[Discrepancy], list[str]]:
        notes: list[str] = []
        facts: dict[str, Any] = {}

        def try_call(name: str) -> dict[str, Any]:
            try:
                return runtime.call(name)
            except ToolError as exc:
                notes.append(f"{name}: {exc.message}")
                return {}

        sales = try_call("sales_summary")
        cash = try_call("reconcile_cash")
        stock = try_call("reconcile_stock")
        deliveries = try_call("delivery_status")
        detection = try_call("detect_discrepancies")

        for key in ("gross_sales", "cash_sales", "card_sales", "cash_refunds", "transactions", "items_sold"):
            if key in sales:
                facts[key] = sales[key]
        for key in ("opening_cash", "expected_cash", "counted_cash", "delta", "payouts", "cash_drops"):
            if key in cash:
                facts[key] = cash[key]
        for row in stock.get("variances", []):
            facts[f"delta:{row['sku']}"] = row["delta"]
        for row in deliveries.get("pos", []):
            facts[f"short:{row['po']}"] = row["short"]

        findings = [
            Discrepancy(
                kind=item["kind"],
                target=item["target"],
                severity=item["severity"],
                detail=item["detail"],
                evidence=list(item.get("evidence") or []),
                metrics=dict(item.get("metrics") or {}),
                rule=item.get("rule", ""),
            )
            for item in detection.get("findings", [])
        ]
        findings.sort(key=lambda d: (SEVERITY_ORDER[d.severity], d.kind, d.target))
        return facts, findings, notes
