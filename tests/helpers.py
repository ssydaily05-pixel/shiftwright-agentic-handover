"""Shared fixtures for the test-suite."""
from __future__ import annotations

import json
from pathlib import Path

from shiftwright.ingest import build_context, load_artifacts

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "data" / "scenarios"


def load(scenario: str = "s01", faults: dict | None = None):
    raw = load_artifacts(SCENARIOS / scenario)
    ctx = build_context(
        raw["meta"],
        raw["log"],
        raw["tickets"],
        raw["alerts"],
        raw["inventory"],
        faults=faults or raw["meta"].get("faults"),
    )
    return ctx, raw


def minimal_log(rows: list[str]) -> str:
    header = "event_id,timestamp,actor,type,ref,sku,qty,amount,payment,note"
    return "\n".join([header] + rows)


def ev(
    eid: str,
    ts: str,
    etype: str,
    ref: str = "",
    sku: str = "",
    qty: object = "",
    amount: object = "",
    payment: str = "",
    note: str = "",
) -> str:
    """Build one correctly-formed log row (10 fields, no comma guessing)."""
    return ",".join(
        [eid, ts, "김도현", etype, str(ref), str(sku), str(qty), str(amount), str(payment), str(note)]
    )


BASE_META = {
    "scenario_id": "TEST",
    "site": {"name": "테스트 매장"},
    "shift": {
        "id": "N-TEST",
        "window": {"start": "2026-12-10T22:00", "end": "2026-12-11T06:00"},
        "operator": "김도현",
        "incoming": "박서연",
    },
    "opening_cash": 300_000,
    "counted_cash": 330_000,
}

BASE_INVENTORY = {
    "skus": {"SKU-A": "테스트 상품"},
    "unit_price": {"SKU-A": 1000},
    "opening": {"SKU-A": 10},
    "counted": {"SKU-A": 10},
    "deliveries_expected": [],
}


def ctx_from(rows: list[str], *, meta: dict | None = None, inventory: dict | None = None,
             tickets: dict | None = None, alerts: dict | None = None):
    meta = json.loads(json.dumps(meta or BASE_META))
    return build_context(
        meta,
        minimal_log(rows),
        tickets or {"tickets": []},
        alerts or {"alerts": []},
        json.loads(json.dumps(inventory or BASE_INVENTORY)),
    )
