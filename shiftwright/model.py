"""Core data model for Shiftwright.

Everything here is plain Python + dataclasses so that a trace can be
serialised to JSON with no third-party dependencies.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
SEVERITY_LABEL = {
    "critical": "P0 · critical",
    "high": "P1 · high",
    "medium": "P2 · medium",
    "low": "P3 · low",
}


class ShiftwrightError(Exception):
    """Base class for engine errors that the orchestrator may recover from."""


class InsufficientInput(ShiftwrightError):
    """Raised when a required artefact is missing or unusable.

    The orchestrator turns this into an explicit *refusal*, never a guess.
    """


class ToolError(ShiftwrightError):
    def __init__(self, tool: str, message: str, retryable: bool = True):
        super().__init__(f"{tool}: {message}")
        self.tool = tool
        self.message = message
        self.retryable = retryable


class CircuitOpen(ToolError):
    def __init__(self, tool: str):
        super().__init__(tool, "circuit breaker open — repeated tool failures", retryable=False)


@dataclass(frozen=True)
class Event:
    """One normalised line of the shift log."""

    eid: str
    ts: datetime
    actor: str
    type: str
    ref: str = ""
    sku: str = ""
    qty: int = 0
    amount: int = 0
    payment: str = ""
    note: str = ""
    row: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "eid": self.eid,
            "ts": self.ts.strftime("%Y-%m-%dT%H:%M"),
            "actor": self.actor,
            "type": self.type,
            "ref": self.ref,
            "sku": self.sku,
            "qty": self.qty,
            "amount": self.amount,
            "payment": self.payment,
            "note": self.note,
            "row": self.row,
        }


@dataclass(frozen=True)
class Ticket:
    tid: str
    opened_at: datetime
    priority: str
    status: str
    owner: str
    summary: str
    resolution_note: str = ""
    updated_at: Optional[datetime] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.tid,
            "opened_at": self.opened_at.strftime("%Y-%m-%dT%H:%M"),
            "priority": self.priority,
            "status": self.status,
            "owner": self.owner,
            "summary": self.summary,
            "resolution_note": self.resolution_note,
            "updated_at": self.updated_at.strftime("%Y-%m-%dT%H:%M") if self.updated_at else "",
        }


@dataclass(frozen=True)
class Alert:
    aid: str
    at: datetime
    severity: str
    kind: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.aid,
            "at": self.at.strftime("%Y-%m-%dT%H:%M"),
            "severity": self.severity,
            "type": self.kind,
            "message": self.message,
        }


@dataclass
class Discrepancy:
    """A finding produced by the detector (and independently by the verifier)."""

    kind: str
    target: str
    severity: str
    detail: str
    evidence: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    rule: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (self.kind, self.target)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target,
            "severity": self.severity,
            "detail": self.detail,
            "evidence": list(self.evidence),
            "metrics": dict(self.metrics),
            "rule": self.rule,
        }


@dataclass
class Claim:
    """A single verifier assertion about the handover."""

    cid: str
    kind: str  # numeric | citation | coverage | consistency
    subject: str
    status: str  # pass | fail | downgraded
    reason: str
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cid": self.cid,
            "kind": self.kind,
            "subject": self.subject,
            "status": self.status,
            "reason": self.reason,
            "evidence": list(self.evidence),
        }


@dataclass
class Verification:
    claims: list[Claim] = field(default_factory=list)
    verdict: str = "pass"  # pass | needs_rewrite | escalate
    coverage: dict[str, Any] = field(default_factory=dict)
    attempt: int = 1

    @property
    def failures(self) -> list[Claim]:
        return [c for c in self.claims if c.status == "fail"]

    @property
    def grounding_rate(self) -> float:
        if not self.claims:
            return 0.0
        ok = sum(1 for c in self.claims if c.status == "pass")
        return ok / len(self.claims)

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "attempt": self.attempt,
            "grounding_rate": round(self.grounding_rate, 4),
            "coverage": self.coverage,
            "claims": [c.to_dict() for c in self.claims],
        }


@dataclass
class ShiftContext:
    """What the collector hands to every downstream agent."""

    meta: dict[str, Any]
    events: list[Event]
    tickets: list[Ticket]
    alerts: list[Alert]
    inventory: dict[str, Any]
    integrity: dict[str, Any]
    faults: dict[str, Any] = field(default_factory=dict)
    by_id: dict[str, Event] = field(default_factory=dict)
    evidence: dict[str, dict[str, Any]] = field(default_factory=dict)

    # ---- convenience -------------------------------------------------
    @property
    def window_start(self) -> datetime:
        return datetime.fromisoformat(self.meta["shift"]["window"]["start"])

    @property
    def window_end(self) -> datetime:
        return datetime.fromisoformat(self.meta["shift"]["window"]["end"])

    def events_of(self, *types: str) -> list[Event]:
        wanted = set(types)
        return [e for e in self.events if e.type in wanted]

    def tickets_open(self) -> list[Ticket]:
        return [t for t in self.tickets if t.status in ("open", "in_progress")]

    def ticket(self, tid: str) -> Optional[Ticket]:
        for t in self.tickets:
            if t.tid == tid:
                return t
        return None

    def alert(self, aid: str) -> Optional[Alert]:
        for a in self.alerts:
            if a.aid == aid:
                return a
        return None

    def register_evidence(self, key: str, payload: dict[str, Any]) -> None:
        self.evidence[key] = payload

    def evidence_ids(self, *prefixes: str) -> list[str]:
        return sorted(k for k in self.evidence if k.startswith(prefixes))


def unstable_sort_key(value: str) -> str:
    """Stable, human-readable ordering for ids such as evt-0012 / T-1180."""
    return value
