"""Deterministic reconciliation maths.

These functions are the only place numbers are produced.  The writer agent may
only repeat them; the verifier agent recomputes them from the raw events
independently, which is what makes hallucinated figures detectable.
"""
from __future__ import annotations

from typing import Any

from .model import Event, ShiftContext

CASH_TOLERANCE = 5_000  # KRW — below this a drawer difference is a counting rounding


def voided_refs(ctx: ShiftContext) -> set[str]:
    return {e.ref for e in ctx.events_of("void") if e.ref}


def live_sales(ctx: ShiftContext) -> list[Event]:
    voided = voided_refs(ctx)
    return [e for e in ctx.events_of("sale") if e.ref not in voided]


def live_refunds(ctx: ShiftContext) -> list[Event]:
    voided = voided_refs(ctx)
    return [e for e in ctx.events_of("refund") if e.ref not in voided]


def sales_totals(ctx: ShiftContext) -> dict[str, Any]:
    sales = live_sales(ctx)
    refunds = live_refunds(ctx)
    cash = sum(e.amount for e in sales if e.payment == "cash")
    card = sum(e.amount for e in sales if e.payment != "cash")
    refund_cash = sum(e.amount for e in refunds if e.payment == "cash")
    refund_card = sum(e.amount for e in refunds if e.payment != "cash")
    return {
        "transactions": len(sales),
        "gross_sales": cash + card,
        "cash_sales": cash,
        "card_sales": card,
        "cash_refunds": refund_cash,
        "card_refunds": refund_card,
        "voids": len(voided_refs(ctx)),
        "items_sold": sum(e.qty for e in sales),
    }


def cash_ledger(ctx: ShiftContext) -> dict[str, Any]:
    totals = sales_totals(ctx)
    payouts = ctx.events_of("payout")
    drops = ctx.events_of("cash_drop")
    payout_sum = sum(e.amount for e in payouts)
    drop_sum = sum(e.amount for e in drops)
    opening = int(ctx.meta.get("opening_cash") or 0)
    expected = opening + totals["cash_sales"] - totals["cash_refunds"] - payout_sum - drop_sum
    counted_raw = ctx.meta.get("counted_cash")
    counted = None if counted_raw is None else int(counted_raw)
    delta = None if counted is None else counted - expected
    return {
        "opening_cash": opening,
        "cash_sales": totals["cash_sales"],
        "cash_refunds": totals["cash_refunds"],
        "payouts": payout_sum,
        "cash_drops": drop_sum,
        "expected_cash": expected,
        "counted_cash": counted,
        "delta": delta,
        "payout_events": [e.eid for e in payouts],
        "drop_events": [e.eid for e in drops],
    }


def stock_ledger(ctx: ShiftContext) -> list[dict[str, Any]]:
    opening = (ctx.inventory.get("opening") or {})
    counted = (ctx.inventory.get("counted") or {})
    names = (ctx.inventory.get("skus") or {})
    prices = (ctx.inventory.get("unit_price") or {})
    skus = sorted(set(opening) | set(counted))

    rows: list[dict[str, Any]] = []
    for sku in skus:
        sold = sum(e.qty for e in live_sales(ctx) if e.sku == sku)
        refunded = sum(e.qty for e in live_refunds(ctx) if e.sku == sku)
        received = sum(e.qty for e in ctx.events_of("delivery") if e.sku == sku)
        waste = sum(e.qty for e in ctx.events_of("waste") if e.sku == sku)
        open_qty = int(opening.get(sku, 0))
        expected = open_qty + received - sold + refunded - waste
        counted_qty = None if sku not in counted else int(counted[sku])
        delta = None if counted_qty is None else counted_qty - expected
        rows.append(
            {
                "sku": sku,
                "name": names.get(sku, sku),
                "unit_price": int(prices.get(sku, 0)),
                "opening": open_qty,
                "received": received,
                "sold": sold,
                "refunded": refunded,
                "waste": waste,
                "expected": expected,
                "counted": counted_qty,
                "delta": delta,
                "value_at_risk": abs(delta or 0) * int(prices.get(sku, 0)),
            }
        )
    return rows


def delivery_ledger(ctx: ShiftContext) -> list[dict[str, Any]]:
    expected = (ctx.inventory.get("deliveries_expected") or [])
    received: dict[str, int] = {}
    events_by_po: dict[str, list[str]] = {}
    for e in ctx.events_of("delivery"):
        received[e.ref] = received.get(e.ref, 0) + e.qty
        events_by_po.setdefault(e.ref, []).append(e.eid)
    rows = []
    for po in expected:
        po_id = po["po"]
        got = received.get(po_id, 0)
        rows.append(
            {
                "po": po_id,
                "sku": po["sku"],
                "name": (ctx.inventory.get("skus") or {}).get(po["sku"], po["sku"]),
                "ordered": int(po["qty"]),
                "received": got,
                "short": max(0, int(po["qty"]) - got),
                "evidence": events_by_po.get(po_id, []),
            }
        )
    return rows


def open_tickets(ctx: ShiftContext) -> list[dict[str, Any]]:
    rows = []
    for t in ctx.tickets_open():
        age_h = (ctx.window_end - t.opened_at).total_seconds() / 3600
        touched = [e.eid for e in ctx.events_of("ticket_update", "incident") if e.ref == t.tid]
        rows.append(
            {
                "ticket": t.tid,
                "priority": t.priority,
                "status": t.status,
                "owner": t.owner,
                "summary": t.summary,
                "age_hours": round(age_h, 1),
                "opened_before_shift": t.opened_at < ctx.window_start,
                "touched_this_shift": bool(touched),
                "evidence": touched,
            }
        )
    return rows


def unacked_alerts(ctx: ShiftContext) -> list[dict[str, Any]]:
    acked = {e.ref for e in ctx.events_of("alert_ack")}
    rows = []
    for a in ctx.alerts:
        rows.append(
            {
                "alert": a.aid,
                "severity": a.severity,
                "type": a.kind,
                "message": a.message,
                "acknowledged": a.aid in acked,
                "at": a.at.strftime("%Y-%m-%dT%H:%M"),
            }
        )
    return rows


def fmt_krw(value: int | None) -> str:
    if value is None:
        return "n/a"
    sign = "-" if value < 0 else ""
    return f"{sign}{abs(value):,}원"
