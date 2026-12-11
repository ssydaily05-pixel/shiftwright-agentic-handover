"""The rule catalogue — deterministic cross-checks over a shift.

Each rule is a pure function of ShiftContext and returns zero or more
Discrepancy objects.  Rules are intentionally small and independently
testable; the detector agent runs the catalogue, and the verifier agent runs it
again from scratch, so a handover cannot hide a finding by simply omitting it.
"""
from __future__ import annotations

from typing import Any, Callable

from . import calc
from .model import SEVERITY_ORDER, Discrepancy, ShiftContext

CASH_ROUNDING = calc.CASH_TOLERANCE
CASH_DROP_THRESHOLD = 300_000  # KRW in the drawer triggers a safe drop

RULES: list[dict[str, str]] = [
    {"id": "R-CASH-01", "name": "cash_reconciliation", "description": "drawer: opening + cash sales - refunds - payouts - drops vs counted"},
    {"id": "R-CASH-02", "name": "payout_authorisation", "description": "cash payouts must carry a voucher reference"},
    {"id": "R-CASH-03", "name": "negative_cash", "description": "expected drawer balance must not be negative"},
    {"id": "R-STOCK-01", "name": "stock_reconciliation", "description": "opening + received - sold + refunded - waste vs counted, per SKU"},
    {"id": "R-STOCK-02", "name": "negative_stock", "description": "computed closing stock must not be negative"},
    {"id": "R-DELIV-01", "name": "supplier_shortage", "description": "received quantity vs purchase order"},
    {"id": "R-DELIV-02", "name": "unexpected_delivery", "description": "delivery booked against no purchase order"},
    {"id": "R-TICKET-01", "name": "unresolved_critical", "description": "critical/high tickets still open at shift end"},
    {"id": "R-TICKET-02", "name": "handover_omission", "description": "carried-over ticket with no contact this shift"},
    {"id": "R-TICKET-03", "name": "resolution_without_note", "description": "ticket closed without a resolution note"},
    {"id": "R-ALERT-01", "name": "unacknowledged_alert", "description": "warning-or-worse alert with no acknowledgement"},
    {"id": "R-LOG-01", "name": "duplicate_transaction", "description": "same transaction id booked twice"},
    {"id": "R-LOG-02", "name": "timestamp_anomaly", "description": "event timestamped outside the shift window"},
    {"id": "R-CHECK-01", "name": "closing_checklist", "description": "required closing steps: cash count, cash drop, temperature log, signature"},
    {"id": "R-LOG-03", "name": "status_contradiction", "description": "log says resolved while the ticket is still open"},
]

RESOLVED_HINTS = ("해결", "조치 완료", "복구", "정상화", "resolved", "fixed", "restored")


def _sev(delta: int, warn: int, high: int, critical: int) -> str:
    d = abs(delta)
    if d >= critical:
        return "critical"
    if d >= high:
        return "high"
    if d >= warn:
        return "medium"
    return "low"


def rule_cash_reconciliation(ctx: ShiftContext) -> list[Discrepancy]:
    ledger = calc.cash_ledger(ctx)
    if ledger["counted_cash"] is None:
        return [
            Discrepancy(
                kind="CASH_VARIANCE",
                target="cash",
                severity="high",
                detail="금액 미확인: 마감 현금 계수 기록이 없어 차액을 계산할 수 없음",
                evidence=["cash:drawer"],
                metrics={"counted_cash": None, "expected_cash": ledger["expected_cash"]},
                rule="R-CASH-01",
            )
        ]
    delta = int(ledger["delta"])
    if abs(delta) <= CASH_ROUNDING:
        return []
    severity = _sev(delta, warn=1, high=100_000, critical=300_000)
    direction = "과다" if delta > 0 else "부족"
    return [
        Discrepancy(
            kind="CASH_VARIANCE",
            target="cash",
            severity=severity,
            detail=(
                f"현금 차액 {calc.fmt_krw(abs(delta))} {direction} "
                f"(계산 {calc.fmt_krw(ledger['expected_cash'])} vs 계수 {calc.fmt_krw(ledger['counted_cash'])})"
            ),
            evidence=["cash:drawer"] + ledger["payout_events"] + ledger["drop_events"],
            metrics={
                "expected_cash": ledger["expected_cash"],
                "counted_cash": ledger["counted_cash"],
                "delta": delta,
            },
            rule="R-CASH-01",
        )
    ]


def rule_payout_authorisation(ctx: ShiftContext) -> list[Discrepancy]:
    out = []
    for event in ctx.events_of("payout"):
        if not event.ref:
            out.append(
                Discrepancy(
                    kind="UNMATCHED_PAYOUT",
                    target=event.eid,
                    severity="medium",
                    detail=f"전표 번호 없는 현금 지출 {calc.fmt_krw(event.amount)} — {event.note or '사유 미기재'}",
                    evidence=[event.eid],
                    metrics={"amount": event.amount},
                    rule="R-CASH-02",
                )
            )
    return out


def rule_negative_cash(ctx: ShiftContext) -> list[Discrepancy]:
    ledger = calc.cash_ledger(ctx)
    if ledger["expected_cash"] < 0:
        return [
            Discrepancy(
                kind="NEGATIVE_CASH",
                target="cash",
                severity="high",
                detail=f"계산상 마감 현금이 음수({calc.fmt_krw(ledger['expected_cash'])}) — 거래 누락 의심",
                evidence=["cash:drawer"] + ledger["payout_events"] + ledger["drop_events"],
                metrics={"expected_cash": ledger["expected_cash"]},
                rule="R-CASH-03",
            )
        ]
    return []


def rule_stock_reconciliation(ctx: ShiftContext) -> list[Discrepancy]:
    out = []
    for row in calc.stock_ledger(ctx):
        if row["delta"] is None:
            continue
        delta = int(row["delta"])
        if delta == 0:
            continue
        severity = _sev(delta, warn=3, high=10, critical=40)
        if severity == "low" and row["value_at_risk"] >= 20_000:
            severity = "medium"
        direction = "과다" if delta > 0 else "부족"
        out.append(
            Discrepancy(
                kind="STOCK_VARIANCE",
                target=row["sku"],
                severity=severity,
                detail=(
                    f"{row['name']} 재고 {abs(delta)}개 {direction} "
                    f"(계산 {row['expected']} vs 계수 {row['counted']})"
                ),
                evidence=[f"sku:{row['sku']}"] + [e.eid for e in ctx.events_of("delivery", "waste") if e.sku == row["sku"]],
                metrics={
                    "sku": row["sku"],
                    "delta": delta,
                    "expected": row["expected"],
                    "counted": row["counted"],
                    "value_at_risk": row["value_at_risk"],
                },
                rule="R-STOCK-01",
            )
        )
    return out


def rule_negative_stock(ctx: ShiftContext) -> list[Discrepancy]:
    out = []
    for row in calc.stock_ledger(ctx):
        if row["expected"] < 0:
            out.append(
                Discrepancy(
                    kind="NEGATIVE_STOCK",
                    target=row["sku"],
                    severity="high",
                    detail=f"{row['name']} 계산 재고가 음수({row['expected']}) — 입고 누락 의심",
                    evidence=[f"sku:{row['sku']}"],
                    metrics={"expected": row["expected"]},
                    rule="R-STOCK-02",
                )
            )
    return out


def rule_supplier_shortage(ctx: ShiftContext) -> list[Discrepancy]:
    out = []
    for row in calc.delivery_ledger(ctx):
        if row["short"] > 0:
            out.append(
                Discrepancy(
                    kind="SUPPLIER_SHORTAGE",
                    target=row["po"],
                    severity="high",
                    detail=f"{row['name']} 발주 {row['ordered']}개 중 {row['received']}개 입고 — {row['short']}개 미입고",
                    evidence=[f"po:{row['po']}"] + row["evidence"],
                    metrics={"ordered": row["ordered"], "received": row["received"], "short": row["short"]},
                    rule="R-DELIV-01",
                )
            )
    return out


def rule_unexpected_delivery(ctx: ShiftContext) -> list[Discrepancy]:
    known = {po["po"] for po in (ctx.inventory.get("deliveries_expected") or [])}
    out = []
    for po in sorted({e.ref for e in ctx.events_of("delivery") if e.ref and e.ref not in known}):
        out.append(
            Discrepancy(
                kind="CONTRADICTION",
                target=f"po:{po}",
                severity="medium",
                detail=f"발주 기록에 없는 입고 {po} — 전표 대조 필요",
                evidence=[f"po:{po}"] + [e.eid for e in ctx.events_of("delivery") if e.ref == po],
                metrics={"po": po},
                rule="R-DELIV-02",
            )
        )
    return out


def rule_unresolved_critical(ctx: ShiftContext) -> list[Discrepancy]:
    out = []
    for row in calc.open_tickets(ctx):
        if row["priority"] not in ("critical", "high"):
            continue
        out.append(
            Discrepancy(
                kind="UNRESOLVED_CRITICAL",
                target=row["ticket"],
                severity="critical" if row["priority"] == "critical" else "high",
                detail=f"{row['summary']} — {row['age_hours']}시간째 {row['status']} 상태",
                evidence=[f"ticket:{row['ticket']}"] + row["evidence"],
                metrics={"priority": row["priority"], "status": row["status"], "age_hours": row["age_hours"]},
                rule="R-TICKET-01",
            )
        )
    return out


def rule_handover_omission(ctx: ShiftContext) -> list[Discrepancy]:
    out = []
    for row in calc.open_tickets(ctx):
        if not row["opened_before_shift"] or row["touched_this_shift"]:
            continue
        severity = "high" if row["priority"] in ("critical", "high") else "medium"
        out.append(
            Discrepancy(
                kind="HANDOVER_OMISSION",
                target=row["ticket"],
                severity=severity,
                detail=f"이전 근무에서 넘어온 {row['summary']} 건이 이번 근무 로그에 언급 없음",
                evidence=[f"ticket:{row['ticket']}"],
                metrics={"priority": row["priority"], "age_hours": row["age_hours"]},
                rule="R-TICKET-02",
            )
        )
    return out


def rule_resolution_without_note(ctx: ShiftContext) -> list[Discrepancy]:
    out = []
    for ticket in ctx.tickets:
        if ticket.status not in ("resolved", "closed"):
            continue
        if ticket.resolution_note.strip():
            continue
        out.append(
            Discrepancy(
                kind="CONTRADICTION",
                target=f"ticket:{ticket.tid}",
                severity="medium",
                detail=f"{ticket.summary} — 종료 처리됐지만 조치 내역이 비어 있음",
                evidence=[f"ticket:{ticket.tid}"],
                metrics={"status": ticket.status},
                rule="R-TICKET-03",
            )
        )
    return out


def rule_unacknowledged_alert(ctx: ShiftContext) -> list[Discrepancy]:
    out = []
    for row in calc.unacked_alerts(ctx):
        if row["acknowledged"] or row["severity"] == "low":
            continue
        out.append(
            Discrepancy(
                kind="ALERT_UNACKNOWLEDGED",
                target=row["alert"],
                severity="critical" if row["severity"] == "critical" else "high",
                detail=f"{row['message']} — 경보 확인 기록 없음",
                evidence=[f"alert:{row['alert']}"],
                metrics={"severity": row["severity"], "type": row["type"]},
                rule="R-ALERT-01",
            )
        )
    return out


def rule_duplicate_transaction(ctx: ShiftContext) -> list[Discrepancy]:
    seen: dict[str, list[str]] = {}
    for event in ctx.events_of("sale"):
        if event.ref:
            seen.setdefault(event.ref, []).append(event.eid)
    out = []
    for txn, eids in seen.items():
        if len(eids) > 1:
            out.append(
                Discrepancy(
                    kind="DUPLICATE_ENTRY",
                    target=txn,
                    severity="medium",
                    detail=f"거래 {txn}이 {len(eids)}번 기록됨 — 이중 입력 확인 필요",
                    evidence=eids,
                    metrics={"count": len(eids)},
                    rule="R-LOG-01",
                )
            )
    return out


def rule_timestamp_anomaly(ctx: ShiftContext) -> list[Discrepancy]:
    out = []
    for event in ctx.events:
        if ctx.window_start <= event.ts <= ctx.window_end:
            continue
        severity = "medium" if event.type in ("sale", "refund", "payout", "cash_drop") else "low"
        out.append(
            Discrepancy(
                kind="TIMESTAMP_ANOMALY",
                target=event.eid,
                severity=severity,
                detail=f"{event.type} 기록 시각 {event.ts.strftime('%H:%M')}이 근무 시간 밖",
                evidence=[event.eid],
                metrics={"ts": event.ts.strftime("%Y-%m-%dT%H:%M")},
                rule="R-LOG-02",
            )
        )
    return out


def rule_closing_checklist(ctx: ShiftContext) -> list[Discrepancy]:
    out: list[Discrepancy] = []
    ledger = calc.cash_ledger(ctx)
    events = ctx.events

    if ledger["counted_cash"] is None:
        out.append(
            Discrepancy(
                kind="MISSING_STEP",
                target="cash_count",
                severity="high",
                detail="마감 현금 계수 기록이 없음",
                evidence=["cash:drawer"],
                rule="R-CHECK-01",
            )
        )

    if ledger["cash_sales"] >= CASH_DROP_THRESHOLD and not ledger["drop_events"]:
        out.append(
            Discrepancy(
                kind="MISSING_STEP",
                target="cash_drop",
                severity="high",
                detail=f"현금 매출 {calc.fmt_krw(ledger['cash_sales'])} — 금고 이체 기록 없음",
                evidence=[f"cash:drawer"] + [e.eid for e in calc.live_sales(ctx) if e.payment == "cash"],
                metrics={"cash_sales": ledger["cash_sales"]},
                rule="R-CHECK-01",
            )
        )

    temp_alerts = [a for a in ctx.alerts if a.kind in ("fridge_temp", "temperature")]
    if temp_alerts and not any(e.type == "temp_log" for e in events):
        out.append(
            Discrepancy(
                kind="MISSING_STEP",
                target="temp_log",
                severity="high",
                detail="냉장 온도 경보가 있었지만 온도 실측 기록이 없음",
                evidence=[f"alert:{a.aid}" for a in temp_alerts],
                rule="R-CHECK-01",
            )
        )

    if not any(e.type == "signature" for e in events):
        out.append(
            Discrepancy(
                kind="MISSING_STEP",
                target="signature",
                severity="medium",
                detail="인수인계 서명 기록이 없음",
                evidence=[],
                rule="R-CHECK-01",
            )
        )
    return out


def rule_status_contradiction(ctx: ShiftContext) -> list[Discrepancy]:
    out = []
    for event in ctx.events_of("incident", "ticket_update"):
        if not event.ref:
            continue
        text = f"{event.note}".lower()
        if not any(hint in text for hint in RESOLVED_HINTS):
            continue
        ticket = ctx.ticket(event.ref)
        if ticket is None or ticket.status in ("resolved", "closed"):
            continue
        out.append(
            Discrepancy(
                kind="CONTRADICTION",
                target=f"ticket:{event.ref}",
                severity="high",
                detail=f"로그에는 '{event.note}'로 기록됐지만 티켓 {event.ref}는 아직 {ticket.status}",
                evidence=[event.eid, f"ticket:{ticket.tid}"],
                rule="R-LOG-03",
            )
        )
    return out


RULE_FUNCS: list[Callable[[ShiftContext], list[Discrepancy]]] = [
    rule_cash_reconciliation,
    rule_payout_authorisation,
    rule_negative_cash,
    rule_stock_reconciliation,
    rule_negative_stock,
    rule_supplier_shortage,
    rule_unexpected_delivery,
    rule_unresolved_critical,
    rule_handover_omission,
    rule_resolution_without_note,
    rule_unacknowledged_alert,
    rule_duplicate_transaction,
    rule_timestamp_anomaly,
    rule_closing_checklist,
    rule_status_contradiction,
]


def detect(ctx: ShiftContext) -> list[Discrepancy]:
    """Run the whole catalogue and return findings worst-first."""
    found: list[Discrepancy] = []
    for func in RULE_FUNCS:
        found.extend(func(ctx))
    dedup: dict[tuple[str, str], Discrepancy] = {}
    for item in found:
        # A single target may be reported by two rules; keep the worse one.
        prev = dedup.get(item.key)
        if prev is None or SEVERITY_ORDER[item.severity] < SEVERITY_ORDER[prev.severity]:
            dedup[item.key] = item
    return sorted(dedup.values(), key=lambda d: (SEVERITY_ORDER[d.severity], d.kind, d.target))


def rule_coverage() -> list[dict[str, Any]]:
    return list(RULES)
