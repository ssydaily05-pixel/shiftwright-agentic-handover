"""Collector agent — reads every artefact through the tool layer.

Failures are not fatal by default: a missing alert feed degrades the run (the
handover is marked unverified and escalated) while a missing shift log makes the
run *refuse*, because without the log there is nothing to hand over.
"""
from __future__ import annotations

from typing import Any

from ..ingest import build_context
from ..model import InsufficientInput, ShiftContext, ToolError
from ..tools import ToolRuntime


class CollectorAgent:
    name = "collector"

    def run(self, meta: dict[str, Any], runtime: ToolRuntime) -> tuple[ShiftContext, list[str]]:
        gaps: list[str] = []
        artefacts: dict[str, Any] = {}

        try:
            artefacts["log"] = runtime.call("read_shift_log")["csv"]
        except ToolError as exc:
            raise InsufficientInput(f"shift log unreadable ({exc.message})") from exc

        for tool, key in (("read_tickets", "tickets"), ("read_alerts", "alerts"), ("read_inventory", "inventory")):
            try:
                artefacts[key] = runtime.call(tool)["payload"]
            except ToolError as exc:
                gaps.append(f"{key}: {exc.message}")
                artefacts[key] = {} if key != "tickets" else {"tickets": []}
                if key == "alerts":
                    artefacts[key] = {"alerts": []}

        ctx = build_context(
            meta,
            artefacts["log"],
            artefacts["tickets"],
            artefacts["alerts"],
            artefacts["inventory"],
            faults=meta.get("faults"),
        )
        ctx.integrity["tool_gaps"] = gaps
        runtime.ctx = ctx
        return ctx, gaps
