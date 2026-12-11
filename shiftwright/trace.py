"""Run trace: the artifact the trace viewer and the evaluation both read."""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime
from typing import Any, Optional

from .tools import ToolRecord, ToolRuntime


class TraceRecorder:
    def __init__(self, runtime: ToolRuntime, scenario_id: str, run_id: Optional[str] = None):
        self.runtime = runtime
        self.scenario_id = scenario_id
        self.run_id = run_id or f"run-{uuid.uuid4().hex[:10]}"
        self.started_at = datetime.now().isoformat(timespec="seconds")
        self.started = time.perf_counter()
        self.steps: list[dict[str, Any]] = []
        self._open: Optional[dict[str, Any]] = None
        self._open_mark = 0
        self.notes: list[str] = []

    def _close_open(self) -> None:
        """Attach the tool calls that happened *during* the open step."""
        if self._open is None:
            return
        records: list[ToolRecord] = self.runtime.records[self._open_mark :]
        self._open["tool_calls"] = [r.to_dict() for r in records]
        self._open["tokens"] = sum(r.tokens for r in records)
        self._open = None

    def step(
        self,
        agent: str,
        action: str,
        status: str = "ok",
        detail: str = "",
        data: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        self._close_open()
        step = {
            "seq": len(self.steps) + 1,
            "agent": agent,
            "action": action,
            "status": status,
            "detail": detail,
            "ms": 0.0,
            "tokens": 0,
            "tool_calls": [],
            "data": data or {},
        }
        self.steps.append(step)
        self._open = step
        self._open_mark = len(self.runtime.records)
        return step

    def close_step(self, step: dict[str, Any], started: float) -> None:
        step["ms"] = round((time.perf_counter() - started) * 1000, 1)

    def finish(self, result: dict[str, Any]) -> dict[str, Any]:
        self._close_open()
        elapsed_ms = (time.perf_counter() - self.started) * 1000
        return {
            "run_id": self.run_id,
            "scenario_id": self.scenario_id,
            "started_at": self.started_at,
            "elapsed_ms": round(elapsed_ms, 1),
            "status": result.get("status", "ok"),
            "reason": result.get("reason", ""),
            "metrics": {
                "steps": len(self.steps),
                "tool_calls": self.runtime.calls,
                "tokens": self.runtime.tokens,
                "budget_calls": self.runtime.budget_calls,
                "budget_tokens": self.runtime.budget_tokens,
                "open_circuits": sorted(self.runtime.open_circuits),
                "writer_attempts": result.get("writer_attempts", 1),
            },
            "steps": self.steps,
            "result": {k: v for k, v in result.items() if k != "trace"},
        }

    def dump(self, path: str, result: dict[str, Any]) -> None:
        payload = self.finish(result)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=1)
