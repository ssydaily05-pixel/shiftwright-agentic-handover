"""The orchestrator: routing, retries, budget, circuit breaker, trace.

The loop is deliberately boring and observable:

    intake -> collector -> detector -> writer -> verifier
                                        ^          |
                                        └─ rewrite ┘  (once)
    pass -> deliver (human-gated) · fail twice -> escalate · no log -> refuse

Every transition is a recorded trace step, so a reviewer can see not only the
answer but how the system behaved when a tool failed or the writer got a number
wrong.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Optional

from .agents.collector import CollectorAgent
from .agents.detector import DetectorAgent
from .agents.verifier import VerifierAgent
from .agents.writer import WriterAgent
from .ingest import load_artifacts
from .model import InsufficientInput, ShiftContext, ToolError
from .provider import NarrativeProvider, default_provider
from .tools import build_runtime
from .trace import TraceRecorder

MAX_WRITER_ATTEMPTS = 2


class Orchestrator:
    def __init__(
        self,
        provider: Optional[NarrativeProvider] = None,
        allow_external: bool = False,
        budget_calls: int = 120,
        budget_tokens: int = 60_000,
        max_writer_attempts: int = MAX_WRITER_ATTEMPTS,
    ):
        self.provider = provider or default_provider()
        self.allow_external = allow_external
        self.budget_calls = budget_calls
        self.budget_tokens = budget_tokens
        self.max_writer_attempts = max_writer_attempts

    # ------------------------------------------------------------------
    def run(self, root: str | Path, run_id: Optional[str] = None) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            raw = load_artifacts(root)
        except InsufficientInput as exc:
            return {
                "run_id": run_id or "run-refused",
                "scenario_id": Path(root).name,
                "status": "refused",
                "reason": str(exc),
                "steps": [{"seq": 1, "agent": "orchestrator", "action": "intake", "status": "refused",
                           "detail": str(exc), "ms": round((time.perf_counter() - started) * 1000, 1),
                           "tokens": 0, "tool_calls": [], "data": {}}],
                "result": {"status": "refused", "reason": str(exc)},
                "metrics": {"steps": 1, "tool_calls": 0, "tokens": 0},
            }

        meta = raw["meta"]
        runtime = build_runtime(
            meta,
            raw,
            budget_calls=self.budget_calls,
            budget_tokens=self.budget_tokens,
            allow_external=self.allow_external,
        )
        trace = TraceRecorder(runtime, meta.get("scenario_id", Path(root).name), run_id)

        result: dict[str, Any] = {
            "status": "ok",
            "reason": "",
            "scenario_id": meta.get("scenario_id"),
            "category": meta.get("category"),
            "writer_attempts": 1,
        }

        # 1. collector -------------------------------------------------
        step = trace.step("orchestrator", "intake", detail="아티팩트 5종 로드")
        step["ms"] = round((time.perf_counter() - started) * 1000, 1)

        phase = time.perf_counter()
        step = trace.step("collector", "collect", detail="로그·티켓·경보·재고 수집")
        try:
            ctx, gaps = CollectorAgent().run(meta, runtime)
        except InsufficientInput as exc:
            result.update(status="refused", reason=str(exc))
            step.update(status="refused", detail=str(exc))
            trace.close_step(step, phase)
            return trace.finish(result)
        except ToolError as exc:
            result.update(status="escalated", reason=f"collector failed: {exc.message}")
            step.update(status="failed", detail=str(exc))
            trace.close_step(step, phase)
            result["escalation"] = _escalate(runtime, result["reason"])
            return trace.finish(result)
        step["detail"] = (
            f"{len(ctx.events)}개 이벤트 · 티켓 {len(ctx.tickets)} · 경보 {len(ctx.alerts)}"
            + (f" · 결손 {len(gaps)}" if gaps else "")
        )
        step["data"] = {
            "events": len(ctx.events),
            "rejected_rows": len(ctx.integrity["rejected"]),
            "tickets": len(ctx.tickets),
            "alerts": len(ctx.alerts),
            "gaps": gaps,
        }
        step["status"] = "degraded" if gaps else "ok"
        trace.close_step(step, phase)

        # 2. detector --------------------------------------------------
        phase = time.perf_counter()
        step = trace.step("detector", "detect", detail="불일치 규칙 15종 실행")
        try:
            findings, warnings = DetectorAgent().run(ctx, runtime)
        except ToolError as exc:
            result.update(status="escalated", reason=f"detector failed: {exc.message}")
            step.update(status="failed", detail=str(exc))
            trace.close_step(step, phase)
            result["escalation"] = _escalate(runtime, result["reason"])
            return trace.finish(result)

        by_sev: dict[str, int] = {}
        for finding in findings:
            by_sev[finding.severity] = by_sev.get(finding.severity, 0) + 1
        step["detail"] = (
            f"불일치 {len(findings)}건 (P0 {by_sev.get('critical', 0)} / P1 {by_sev.get('high', 0)} / "
            f"P2 {by_sev.get('medium', 0)} / P3 {by_sev.get('low', 0)})"
        )
        step["data"] = {"findings": [f.to_dict() for f in findings], "warnings": warnings}
        step["status"] = "ok" if not warnings else "degraded"
        trace.close_step(step, phase)

        # 3. writer / verifier loop ------------------------------------
        writer = WriterAgent(self.provider)
        verifier = VerifierAgent()
        handover: dict[str, Any] = {}
        verification = None
        verifications: list[dict[str, Any]] = []
        attempt = 1
        while attempt <= self.max_writer_attempts:
            phase = time.perf_counter()
            step = trace.step(
                "writer",
                "write" if attempt == 1 else "rewrite",
                detail="인수인계서 작성" if attempt == 1 else "검증 피드백 반영 재작성",
            )
            try:
                feedback = verification.failures if verification else None
                handover = writer.run(
                    ctx,
                    findings,
                    runtime,
                    attempt=attempt,
                    feedback=[c.to_dict() for c in (feedback or [])],
                )
            except ToolError as exc:
                step.update(status="failed", detail=str(exc))
                trace.close_step(step, phase)
                result.update(status="escalated", reason=f"writer failed: {exc.message}")
                result["escalation"] = _escalate(runtime, result["reason"])
                return trace.finish(result)
            step["detail"] = (
                f"조치 {len(handover['priority_actions'])}건 · 이월 {len(handover['open_items'])}건 · "
                f"불확실 {len(handover['unknowns'])}건"
            )
            step["data"] = {
                "headline": handover["headline"],
                "actions": [a["title"] for a in handover["priority_actions"]],
                "faults_applied": handover["meta"]["faults_applied"],
                "delivery": handover.get("delivery"),
            }
            step["status"] = "degraded" if handover["meta"]["faults_applied"] else "ok"
            trace.close_step(step, phase)

            phase = time.perf_counter()
            step = trace.step(
                "verifier",
                "verify" if attempt == 1 else "reverify",
                detail="수치 재계산·근거·누락 검증",
            )
            verification = verifier.run(ctx, handover, runtime, attempt=attempt)
            verifications.append(verification.to_dict())
            fails = verification.failures
            step["detail"] = (
                f"주장 {len(verification.claims)}건 중 실패 {len(fails)}건 · 판정 {verification.verdict}"
            )
            step["data"] = {
                "verdict": verification.verdict,
                "failed": [c.to_dict() for c in fails],
                "coverage": verification.coverage,
            }
            step["status"] = "ok" if not fails else "failed"
            trace.close_step(step, phase)
            result["writer_attempts"] = attempt

            if verification.verdict == "pass":
                break
            if verification.verdict == "escalate":
                result.update(status="escalated", reason="검증 2회 실패 — 사람에게 이관")
                break
            attempt += 1

        # 4. finalise ---------------------------------------------------
        phase = time.perf_counter()
        step = trace.step("orchestrator", "finalise", detail="결과 확정")
        handover["verification"] = verification.to_dict() if verification else None
        result["handover"] = handover
        result["verification"] = verification.to_dict() if verification else None
        result["verifications"] = verifications
        result["discrepancies"] = [f.to_dict() for f in findings]
        result["integrity"] = ctx.integrity

        if result["status"] == "escalated":
            handover["verified"] = False
            result["escalation"] = _escalate(runtime, result["reason"])
            step["status"] = "escalated"
            step["detail"] = result["reason"]
        elif ctx.integrity.get("tool_gaps"):
            handover["verified"] = False
            result["status"] = "escalated"
            result["reason"] = "데이터 결손 — " + "; ".join(ctx.integrity["tool_gaps"])
            result["escalation"] = _escalate(runtime, result["reason"])
            step["status"] = "escalated"
            step["detail"] = result["reason"]
        else:
            handover["verified"] = True
            step["detail"] = f"검증 통과 · 조치 {len(handover['priority_actions'])}건 · 신뢰도 {handover['confidence']}"
        trace.close_step(step, phase)

        return trace.finish(result)


def _escalate(runtime, reason: str) -> dict[str, Any]:
    payload = {"reason": reason}
    try:
        return runtime.call("escalate_to_human", reason=reason)
    except ToolError as exc:  # pragma: no cover - escalation itself failing
        payload["error"] = exc.message
        return payload


def run_scenario(root: str | Path, **kwargs: Any) -> dict[str, Any]:
    return Orchestrator(**{k: v for k, v in kwargs.items() if k in {
        "provider", "allow_external", "budget_calls", "budget_tokens", "max_writer_attempts"}
    }).run(root)
