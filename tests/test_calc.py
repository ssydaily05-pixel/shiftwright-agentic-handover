"""Reconciliation maths tests."""
from __future__ import annotations

import unittest

from shiftwright import calc

from helpers import ctx_from


ROWS = [
    "evt-0001,2026-12-10T22:05,김도현,sale,TX1,SKU-A,2,2000,cash,",
    "evt-0002,2026-12-10T22:10,김도현,sale,TX2,SKU-A,1,1000,card,",
    "evt-0003,2026-12-10T22:20,김도현,refund,TX3,SKU-A,1,1000,cash,",
    "evt-0004,2026-12-10T22:30,김도현,void,TX2,,,,,,",
    "evt-0005,2026-12-10T23:00,김도현,payout,V-1,,,4000,,",
    "evt-0006,2026-12-11T01:00,김도현,cash_drop,,,,20000,,",
]


class CashLedgerTests(unittest.TestCase):
    def setUp(self):
        self.ctx = ctx_from(ROWS)
        self.ledger = calc.cash_ledger(self.ctx)

    def test_voided_sale_is_excluded(self):
        totals = calc.sales_totals(self.ctx)
        self.assertEqual(totals["transactions"], 1)
        self.assertEqual(totals["gross_sales"], 2000)
        self.assertEqual(totals["card_sales"], 0)

    def test_expected_cash_formula(self):
        # 300,000 + 2,000 (cash sale) - 1,000 (cash refund) - 4,000 (payout) - 20,000 (drop)
        self.assertEqual(self.ledger["expected_cash"], 277_000)

    def test_delta_uses_counted_value(self):
        self.assertEqual(self.ledger["delta"], 330_000 - 277_000)

    def test_missing_count_is_none_not_zero(self):
        ctx = ctx_from(ROWS, meta={**self.ctx.meta, "counted_cash": None})
        self.assertIsNone(calc.cash_ledger(ctx)["counted_cash"])
        self.assertIsNone(calc.cash_ledger(ctx)["delta"])


class StockLedgerTests(unittest.TestCase):
    def test_formula_per_sku(self):
        ctx = ctx_from(
            ROWS
            + [
                "evt-0007,2026-12-10T23:30,김도현,delivery,PO-1,SKU-A,5,,,",
                "evt-0008,2026-12-11T00:30,김도현,waste,,SKU-A,1,,,",
            ]
        )
        row = calc.stock_ledger(ctx)[0]
        # 10 opening + 5 received - 2 sold + 1 refunded - 1 waste
        self.assertEqual(row["expected"], 13)
        self.assertEqual(row["counted"], 10)

    def test_value_at_risk_uses_unit_price(self):
        ctx = ctx_from(ROWS)
        row = calc.stock_ledger(ctx)[0]
        self.assertEqual(row["value_at_risk"], abs(row["delta"]) * 1000)


if __name__ == "__main__":
    unittest.main()
