"""Discrepancy detector agent.

It gathers evidence through tools (so every lookup is budgeted and audited),
then runs the deterministic rule catalogue.  Tool failures here are survivable:
the rules are pure functions of the normalised context.
"""
from __future__ import annotations

from typing import Any

from ..model import Discrepancy, ShiftContext, ToolError
from ..tools import ToolRuntime


class DetectorAgent:
    name = "detector"

    GATHER = ("reconcile_cash", "reconcile_stock", "scan_tickets", "scan_alerts", "check_checklist")

    def run(self, ctx: ShiftContext, runtime: ToolRuntime) -> tuple[list[Discrepancy], list[str]]:
        warnings: list[str] = []
        for tool in self.GATHER:
            try:
                runtime.call(tool)
            except ToolError as exc:
                warnings.append(f"{tool} failed: {exc.message}")

        payload = runtime.call("detect_discrepancies")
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
            for item in payload.get("findings", [])
        ]
        return findings, warnings
