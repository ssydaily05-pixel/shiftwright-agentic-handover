"""Rule catalogue tests — one behavioural assertion per rule family."""
from __future__ import annotations

import unittest

from shiftwright.rules import detect

from helpers import ctx_from, ev


def kinds(ctx) -> set[tuple[str, str]]:
    return {(d.kind, d.target) for d in detect(ctx)}


CLEAN_ROWS = [
    ev("evt-0001", "2026-12-11T05:50", "temp_log", note="냉장 3.9도"),
    ev("evt-0002", "2026-12-11T05:55", "signature", note="인수인계 확인"),
]
CLEAN_META = {
    "scenario_id": "CLEAN",
    "site": {"name": "테스트"},
    "shift": {
        "id": "N",
        "window": {"start": "2026-12-10T22:00", "end": "2026-12-11T06:00"},
        "operator": "김도현",
        "incoming": "박서연",
    },
    "opening_cash": 300_000,
    "counted_cash": 300_000,
}
CLEAN_INVENTORY = {
    "skus": {"SKU-A": "상품"},
    "unit_price": {"SKU-A": 1000},
    "opening": {"SKU-A": 10},
    "counted": {"SKU-A": 10},
    "deliveries_expected": [],
}

CASH_SALE = ev("evt-0003", "2026-12-10T22:05", "sale", ref="TX1", sku="SKU-A", qty=1, amount=1000, payment="cash")


class CleanNightTests(unittest.TestCase):
    def test_clean_night_has_no_findings(self):
        self.assertEqual(kinds(ctx_from(CLEAN_ROWS, meta=CLEAN_META, inventory=CLEAN_INVENTORY)), set())

    def test_rounding_within_tolerance_is_ignored(self):
        ctx = ctx_from(CLEAN_ROWS, meta={**CLEAN_META, "counted_cash": 300_000 - 4_800})
        self.assertEqual([d for d in detect(ctx) if d.kind == "CASH_VARIANCE"], [])


class CashRuleTests(unittest.TestCase):
    def test_cash_shortage_tiers(self):
        cases = [(3_000, 0, "below tolerance"), (6_000, 1, "medium"), (120_000, 1, "high"), (310_000, 1, "critical")]
        for delta, count, expected in cases:
            with self.subTest(delta=delta):
                ctx = ctx_from(
                    CLEAN_ROWS + [CASH_SALE],
                    meta={**CLEAN_META, "counted_cash": 301_000 - delta},
                )
                found = [d for d in detect(ctx) if d.kind == "CASH_VARIANCE"]
                self.assertEqual(len(found), count)
                if found:
                    self.assertEqual(found[0].severity, expected)

    def test_unvouched_payout(self):
        ctx = ctx_from(
            CLEAN_ROWS + [CASH_SALE, ev("evt-0004", "2026-12-10T23:00", "payout", amount=30_000, note="청소비")],
            meta={**CLEAN_META, "counted_cash": 271_000},
        )
        self.assertIn(("UNMATCHED_PAYOUT", "evt-0004"), kinds(ctx))

    def test_negative_cash_is_flagged(self):
        rows = [ev("evt-0001", "2026-12-10T23:00", "payout", ref="V-9", amount=320_000)]
        ctx = ctx_from(rows, meta={**CLEAN_META, "counted_cash": 300_000})
        self.assertIn(("NEGATIVE_CASH", "cash"), kinds(ctx))


class StockRuleTests(unittest.TestCase):
    def test_variance_and_severity(self):
        ctx = ctx_from(CLEAN_ROWS, meta=CLEAN_META, inventory=CLEAN_INVENTORY)
        self.assertEqual(kinds(ctx), set())

    def test_missing_units_are_reported(self):
        ctx = ctx_from(
            CLEAN_ROWS,
            meta=CLEAN_META,
            inventory={**CLEAN_INVENTORY, "opening": {"SKU-A": 40}, "counted": {"SKU-A": 28}},
        )
        found = [d for d in detect(ctx) if d.kind == "STOCK_VARIANCE"]
        self.assertEqual(found[0].severity, "high")  # 12 units

    def test_negative_stock(self):
        ctx = ctx_from(
            CLEAN_ROWS + [ev("evt-0004", "2026-12-10T23:00", "sale", ref="TX9", sku="SKU-A", qty=4, amount=4000, payment="card")],
            meta=CLEAN_META,
            inventory={**CLEAN_INVENTORY, "opening": {"SKU-A": 2}, "counted": {"SKU-A": 0}},
        )
        self.assertIn(("NEGATIVE_STOCK", "SKU-A"), kinds(ctx))


class DeliveryRuleTests(unittest.TestCase):
    def test_short_delivery(self):
        ctx = ctx_from(
            CLEAN_ROWS + [ev("evt-0004", "2026-12-10T23:00", "delivery", ref="PO-7", sku="SKU-A", qty=6, note="냉장")],
            meta=CLEAN_META,
            inventory={**CLEAN_INVENTORY, "counted": {"SKU-A": 15}, "deliveries_expected": [{"po": "PO-7", "sku": "SKU-A", "qty": 12}]},
        )
        self.assertIn(("SUPPLIER_SHORTAGE", "PO-7"), kinds(ctx))

    def test_delivery_without_order(self):
        ctx = ctx_from(
            CLEAN_ROWS + [ev("evt-0004", "2026-12-10T23:00", "delivery", ref="PO-9", sku="SKU-A", qty=3)],
            meta=CLEAN_META,
            inventory={**CLEAN_INVENTORY, "counted": {"SKU-A": 13}},
        )
        self.assertTrue(any(d.kind == "CONTRADICTION" and d.target == "po:PO-9" for d in detect(ctx)))


class TicketAndAlertRuleTests(unittest.TestCase):
    def test_unresolved_critical_and_omission(self):
        tickets = {
            "tickets": [
                {
                    "id": "T-1",
                    "opened_at": "2026-12-09T20:00",
                    "priority": "critical",
                    "status": "open",
                    "owner": "김도현",
                    "summary": "누수",
                }
            ]
        }
        ctx = ctx_from(CLEAN_ROWS, meta=CLEAN_META, tickets=tickets)
        found = kinds(ctx)
        self.assertIn(("UNRESOLVED_CRITICAL", "T-1"), found)
        self.assertIn(("HANDOVER_OMISSION", "T-1"), found)

    def test_resolution_without_note(self):
        tickets = {
            "tickets": [
                {
                    "id": "T-2",
                    "opened_at": "2026-12-10T23:00",
                    "priority": "medium",
                    "status": "resolved",
                    "owner": "김도현",
                    "summary": "조명",
                    "resolution_note": "",
                }
            ]
        }
        ctx = ctx_from(CLEAN_ROWS, meta=CLEAN_META, tickets=tickets)
        self.assertIn(("CONTRADICTION", "ticket:T-2"), kinds(ctx))

    def test_status_contradiction(self):
        tickets = {
            "tickets": [
                {
                    "id": "T-3",
                    "opened_at": "2026-12-10T23:00",
                    "priority": "high",
                    "status": "open",
                    "owner": "김도현",
                    "summary": "냉동고",
                }
            ]
        }
        rows = CLEAN_ROWS + [ev("evt-0004", "2026-12-10T23:30", "incident", ref="T-3", note="냉동고 조치 완료")]
        ctx = ctx_from(rows, meta=CLEAN_META, tickets=tickets)
        self.assertIn(("CONTRADICTION", "ticket:T-3"), kinds(ctx))

    def test_unacknowledged_alert_needs_ack_event(self):
        alerts = {
            "alerts": [
                {"id": "AL-1", "at": "2026-12-10T23:00", "severity": "critical", "type": "fridge_temp", "message": "온도"}
            ]
        }
        ctx = ctx_from(CLEAN_ROWS, meta=CLEAN_META, alerts=alerts)
        self.assertIn(("ALERT_UNACKNOWLEDGED", "AL-1"), kinds(ctx))

        acked = CLEAN_ROWS + [ev("evt-0004", "2026-12-10T23:05", "alert_ack", ref="AL-1")]
        ctx = ctx_from(acked, meta=CLEAN_META, alerts=alerts)
        self.assertNotIn(("ALERT_UNACKNOWLEDGED", "AL-1"), kinds(ctx))
        self.assertNotIn(("MISSING_STEP", "temp_log"), kinds(ctx))


class LogRuleTests(unittest.TestCase):
    def test_duplicate_transaction(self):
        rows = CLEAN_ROWS + [
            ev("evt-0004", "2026-12-10T23:00", "sale", ref="TX7", sku="SKU-A", qty=1, amount=1000, payment="card"),
            ev("evt-0005", "2026-12-10T23:01", "sale", ref="TX7", sku="SKU-A", qty=1, amount=1000, payment="card"),
        ]
        ctx = ctx_from(rows, meta={**CLEAN_META, "counted_cash": 301_000},
                       inventory={**CLEAN_INVENTORY, "counted": {"SKU-A": 8}})
        self.assertIn(("DUPLICATE_ENTRY", "TX7"), kinds(ctx))

    def test_timestamp_anomaly(self):
        rows = CLEAN_ROWS + [ev("evt-0004", "2026-12-11T06:30", "sale", ref="TX8", sku="SKU-A", qty=1, amount=1000, payment="card")]
        ctx = ctx_from(rows, meta={**CLEAN_META, "counted_cash": 301_000},
                       inventory={**CLEAN_INVENTORY, "counted": {"SKU-A": 9}})
        self.assertIn(("TIMESTAMP_ANOMALY", "evt-0004"), kinds(ctx))


class ChecklistRuleTests(unittest.TestCase):
    def test_signature_missing(self):
        rows = [CLEAN_ROWS[0]]
        ctx = ctx_from(rows, meta=CLEAN_META, inventory=CLEAN_INVENTORY)
        self.assertIn(("MISSING_STEP", "signature"), kinds(ctx))

    def test_cash_drop_required_above_threshold(self):
        rows = [
            ev("evt-0001", "2026-12-10T22:05", "sale", ref="TX1", sku="SKU-A", qty=1, amount=400_000, payment="cash"),
            ev("evt-0002", "2026-12-11T05:55", "signature"),
        ]
        ctx = ctx_from(rows, meta={**CLEAN_META, "counted_cash": 700_000},
                       inventory={**CLEAN_INVENTORY, "counted": {"SKU-A": 9}})
        self.assertIn(("MISSING_STEP", "cash_drop"), kinds(ctx))


if __name__ == "__main__":
    unittest.main()
