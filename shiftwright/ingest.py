"""Ingestion: raw shift artefacts -> validated, normalised events.

The collector agent is deliberately thin; all of the parsing rules live here
so that they can be unit-tested without an orchestrator or a model.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .model import Alert, Event, InsufficientInput, ShiftContext, Ticket

REQUIRED_COLUMNS = [
    "event_id",
    "timestamp",
    "actor",
    "type",
    "ref",
    "sku",
    "qty",
    "amount",
    "payment",
    "note",
]

KNOWN_TYPES = {
    "shift_start",
    "sale",
    "refund",
    "void",
    "payout",
    "cash_drop",
    "delivery",
    "waste",
    "incident",
    "ticket_update",
    "note",
    "alert_ack",
    "temp_log",
    "signature",
    "shift_end",
}

REQUIRED_FILES = ("meta.json", "log.csv", "tickets.json", "alerts.json", "inventory.json")

_DT_FORMATS = ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S")


def parse_dt(value: str) -> datetime:
    text = (value or "").strip()
    for fmt in _DT_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f"unrecognised timestamp: {value!r}")


def _to_int(value: str, field: str, eid: str) -> int:
    text = (value or "").strip()
    if text == "":
        return 0
    try:
        return int(float(text))
    except ValueError as exc:
        raise ValueError(f"{eid}: {field} is not numeric ({value!r})") from exc


def parse_shift_log(csv_text: str) -> tuple[list[Event], list[dict[str, Any]]]:
    """Parse a shift log CSV. Bad rows are rejected with a reason, not guessed."""
    reader = csv.DictReader(io.StringIO(csv_text.strip() + "\n"))
    if reader.fieldnames is None:
        raise InsufficientInput("shift log is empty")
    missing = [c for c in REQUIRED_COLUMNS if c not in reader.fieldnames]
    if missing:
        raise InsufficientInput(f"shift log is missing columns: {', '.join(missing)}")

    events: list[Event] = []
    rejected: list[dict[str, Any]] = []
    for i, raw in enumerate(reader, start=2):
        eid = (raw.get("event_id") or "").strip()
        try:
            if not eid:
                raise ValueError("empty event_id")
            etype = (raw.get("type") or "").strip()
            if etype not in KNOWN_TYPES:
                raise ValueError(f"unknown event type {etype!r}")
            events.append(
                Event(
                    eid=eid,
                    ts=parse_dt(raw.get("timestamp", "")),
                    actor=(raw.get("actor") or "").strip(),
                    type=etype,
                    ref=(raw.get("ref") or "").strip(),
                    sku=(raw.get("sku") or "").strip(),
                    qty=_to_int(raw.get("qty", ""), "qty", eid),
                    amount=_to_int(raw.get("amount", ""), "amount", eid),
                    payment=(raw.get("payment") or "").strip().lower(),
                    note=(raw.get("note") or "").strip(),
                    row=i,
                )
            )
        except ValueError as exc:
            rejected.append({"row": i, "event_id": eid, "reason": str(exc)})
    return events, rejected


def parse_tickets(payload: dict[str, Any]) -> list[Ticket]:
    tickets: list[Ticket] = []
    for i, raw in enumerate(payload.get("tickets", []), start=1):
        tid = (raw.get("id") or "").strip()
        if not tid:
            raise ValueError(f"ticket #{i} has no id")
        tickets.append(
            Ticket(
                tid=tid,
                opened_at=parse_dt(raw.get("opened_at", "")),
                priority=(raw.get("priority") or "medium").strip().lower(),
                status=(raw.get("status") or "open").strip().lower(),
                owner=(raw.get("owner") or "").strip(),
                summary=(raw.get("summary") or "").strip(),
                resolution_note=(raw.get("resolution_note") or "").strip(),
                updated_at=parse_dt(raw["updated_at"]) if raw.get("updated_at") else None,
            )
        )
    return tickets


def parse_alerts(payload: dict[str, Any]) -> list[Alert]:
    alerts: list[Alert] = []
    for i, raw in enumerate(payload.get("alerts", []), start=1):
        aid = (raw.get("id") or "").strip()
        if not aid:
            raise ValueError(f"alert #{i} has no id")
        alerts.append(
            Alert(
                aid=aid,
                at=parse_dt(raw.get("at", "")),
                severity=(raw.get("severity") or "medium").strip().lower(),
                kind=(raw.get("type") or "system").strip().lower(),
                message=(raw.get("message") or "").strip(),
            )
        )
    return alerts


def load_artifacts(root: str | Path) -> dict[str, Any]:
    """Read the five artefacts of a scenario folder. Missing ones are fatal."""
    base = Path(root)
    absent = [name for name in REQUIRED_FILES if not (base / name).is_file()]
    if absent:
        raise InsufficientInput(f"missing required artefacts: {', '.join(absent)}")
    meta = json.loads((base / "meta.json").read_text(encoding="utf-8"))
    log_text = (base / "log.csv").read_text(encoding="utf-8")
    tickets = json.loads((base / "tickets.json").read_text(encoding="utf-8"))
    alerts = json.loads((base / "alerts.json").read_text(encoding="utf-8"))
    inventory = json.loads((base / "inventory.json").read_text(encoding="utf-8"))
    return {
        "meta": meta,
        "log": log_text,
        "tickets": tickets,
        "alerts": alerts,
        "inventory": inventory,
    }


def build_context(
    meta: dict[str, Any],
    log_text: str,
    tickets_payload: dict[str, Any],
    alerts_payload: dict[str, Any],
    inventory: dict[str, Any],
    faults: dict[str, Any] | None = None,
) -> ShiftContext:
    """Validate and normalise every artefact into one ShiftContext."""
    if "shift" not in meta or "window" not in meta["shift"]:
        raise InsufficientInput("meta.json is missing shift.window")

    events, rejected = parse_shift_log(log_text)
    tickets = parse_tickets(tickets_payload)
    alerts = parse_alerts(alerts_payload)

    by_id: dict[str, Event] = {}
    duplicates: list[str] = []
    unique_events: list[Event] = []
    for event in events:
        if event.eid in by_id:
            duplicates.append(event.eid)
            continue
        by_id[event.eid] = event
        unique_events.append(event)

    seen_rows = {e.row for e in events}
    unknown_sku = sorted(
        {
            e.sku
            for e in events
            if e.sku and e.sku not in (inventory.get("skus") or {})
        }
    )

    integrity = {
        "rows_read": len(events) + len(rejected),
        "rows_accepted": len(events),
        "rejected": rejected,
        "duplicate_event_ids": sorted(set(duplicates)),        "unknown_skus": unknown_sku,
        "missing_rows": [r for r in rejected if "empty event_id" in r["reason"]],
    }

    ctx = ShiftContext(
        meta=meta,
        events=unique_events,
        tickets=tickets,
        alerts=alerts,
        inventory=inventory,
        integrity=integrity,
        faults=faults or {},
        by_id=by_id,
    )
    _register_evidence(ctx)
    del seen_rows
    return ctx


def _register_evidence(ctx: ShiftContext) -> None:
    """Every fact the agents may cite gets a stable evidence id."""
    for event in ctx.events:
        ctx.register_evidence(event.eid, {"source": "log", "row": event.row, "type": event.type})
    for ticket in ctx.tickets:
        ctx.register_evidence(f"ticket:{ticket.tid}", {"source": "tickets", "id": ticket.tid})
    for alert in ctx.alerts:
        ctx.register_evidence(f"alert:{alert.aid}", {"source": "alerts", "id": alert.aid})
    for sku in (ctx.inventory.get("skus") or {}):
        ctx.register_evidence(f"sku:{sku}", {"source": "inventory", "id": sku})
    for po in (ctx.inventory.get("deliveries_expected") or []):
        ctx.register_evidence(f"po:{po['po']}", {"source": "inventory", "id": po["po"]})
    ctx.register_evidence("cash:drawer", {"source": "meta", "field": "counted_cash"})


def iter_evidence_rows(ctx: ShiftContext) -> Iterable[dict[str, Any]]:
    for eid in sorted(ctx.evidence):
        yield {"evidence_id": eid, **ctx.evidence[eid]}
