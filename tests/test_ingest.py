"""Ingestion and normalisation tests."""
from __future__ import annotations

import unittest

from shiftwright.ingest import parse_dt, parse_shift_log
from shiftwright.model import InsufficientInput

from helpers import ctx_from, load, minimal_log


class ParseShiftLogTests(unittest.TestCase):
    def test_valid_rows_are_normalised(self):
        events, rejected = parse_shift_log(
            minimal_log(
                [
                    "evt-0001,2026-12-10T22:05,김도현,sale,TX1,SKU-A,2,2600,cash,",
                    "evt-0002,2026-12-10T22:06,김도현,note,,,,,,,인수인계 시작",
                ]
            )
        )
        self.assertEqual(len(events), 2)
        self.assertEqual(rejected, [])
        self.assertEqual(events[0].qty, 2)
        self.assertEqual(events[0].amount, 2600)
        self.assertEqual(events[1].type, "note")

    def test_bad_rows_are_rejected_not_guessed(self):
        events, rejected = parse_shift_log(
            minimal_log(
                [
                    "evt-0001,2026-12-10T22:05,김도현,sale,TX1,SKU-A,2,2600,cash,",
                    "evt-0002,10/12/2026,김도현,sale,TX2,SKU-A,1,1300,cash,",
                    "evt-0003,2026-12-10T22:07,김도현,teleport,TX3,SKU-A,1,1300,cash,",
                    ",2026-12-10T22:08,김도현,sale,TX4,SKU-A,1,1300,cash,",
                    "evt-0005,2026-12-10T22:09,김도현,sale,TX5,SKU-A,many,1300,cash,",
                ]
            )
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(len(rejected), 4)
        reasons = " ".join(r["reason"] for r in rejected)
        self.assertIn("timestamp", reasons)
        self.assertIn("unknown event type", reasons)
        self.assertIn("empty event_id", reasons)
        self.assertIn("not numeric", reasons)

    def test_missing_columns_refuse(self):
        with self.assertRaises(InsufficientInput):
            parse_shift_log("event_id,timestamp\n")

    def test_parse_dt_accepts_two_formats(self):
        self.assertEqual(parse_dt("2026-12-10T22:05").hour, 22)
        self.assertEqual(parse_dt("2026-12-10 22:05:30").second, 30)


class ContextTests(unittest.TestCase):
    def test_duplicate_event_ids_are_reported(self):
        ctx = ctx_from(
            [
                "evt-0001,2026-12-10T22:05,김도현,sale,TX1,SKU-A,1,1000,cash,",
                "evt-0001,2026-12-10T22:06,김도현,sale,TX2,SKU-A,1,1000,cash,",
            ]
        )
        self.assertEqual(ctx.integrity["duplicate_event_ids"], ["evt-0001"])
        self.assertEqual(len(ctx.events), 1)

    def test_counts_tolerate_empty_payment(self):
        ctx = ctx_from(["evt-0001,2026-12-10T22:05,김도현,note,,,,,,,메모"])
        self.assertEqual(ctx.evidence["evt-0001"]["source"], "log")

    def test_real_scenario_has_evidence_for_every_object(self):
        ctx, _ = load("s01")
        self.assertIn("cash:drawer", ctx.evidence)
        for ticket in ctx.tickets:
            self.assertIn(f"ticket:{ticket.tid}", ctx.evidence)
        for alert in ctx.alerts:
            self.assertIn(f"alert:{alert.aid}", ctx.evidence)


if __name__ == "__main__":
    unittest.main()
