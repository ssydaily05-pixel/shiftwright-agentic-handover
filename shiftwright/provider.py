"""The model boundary.

Shiftwright separates *what is true* (tools + rule catalogue) from *how it is
said* (the narrative provider).  Only the writer agent talks to a provider, and
every sentence it produces is re-checked against the tool output by the
verifier, so a weaker or hallucinating model cannot smuggle a number into the
handover.

Two providers ship with the repo:

* ``TemplateProvider`` — deterministic Korean narrative used by the evaluation
  run.  It makes ``python -m shiftwright eval`` fully reproducible and works
  with no API key, which is what a judge needs to re-run the numbers.
* ``LLMProvider`` — OpenAI-compatible chat completion (set
  ``SHIFTWRIGHT_LLM_BASE`` / ``SHIFTWRIGHT_LLM_KEY`` / ``SHIFTWRIGHT_LLM_MODEL``).
  The prompt it sends is ``shiftwright/prompts/writer.md``.  If the call fails,
  the provider degrades to the template provider and records that in the trace.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Protocol

from .calc import fmt_krw
from .model import Discrepancy, ShiftContext

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"


class NarrativeProvider(Protocol):
    name: str

    def headline(self, ctx: ShiftContext, findings: list[Discrepancy]) -> str: ...

    def action(self, ctx: ShiftContext, item: Discrepancy) -> dict[str, str]: ...


ACTION_PLAYBOOK: dict[str, dict[str, str]] = {
    "CASH_VARIANCE": {
        "title": "현금 차액 재확인 및 CCTV 대조",
        "owner": "차기 근무 매니저",
        "due_offset_h": "2",
        "runbook": "금고·계수표를 다시 확인하고, 차액이 {delta} 이상이면 CCTV를 대조해 지출 전표를 찾는다.",
    },
    "UNMATCHED_PAYOUT": {
        "title": "전표 없는 현금 지출 소명 요청",
        "owner": "차기 근무 매니저",
        "due_offset_h": "4",
        "runbook": "지출 사유와 승인자를 확인해 전표를 보완하고, 승인 없는 지출이면 손실 처리 절차로 넘긴다.",
    },
    "NEGATIVE_CASH": {
        "title": "마감 현금 음수 원인 추적",
        "owner": "차기 근무 매니저",
        "due_offset_h": "1",
        "runbook": "누락된 판매·이체 기록을 POS 원장과 대조한다.",
    },
    "STOCK_VARIANCE": {
        "title": "재고 실사 재확인 및 조정",
        "owner": "차기 근무 스태프",
        "due_offset_h": "3",
        "runbook": "해당 SKU를 재계수하고, 차이가 유지되면 폐기·도난·스캔 누락 중 어느 것인지 기록한다.",
    },
    "NEGATIVE_STOCK": {
        "title": "입고 누락 확인",
        "owner": "차기 근무 매니저",
        "due_offset_h": "3",
        "runbook": "입고 전표와 POS 판매를 대조해 누락된 입고를 찾는다.",
    },
    "SUPPLIER_SHORTAGE": {
        "title": "공급사 미입고분 클레임 접수",
        "owner": "차기 근무 매니저",
        "due_offset_h": "12",
        "runbook": "발주서와 입고 전표를 첨부해 공급사에 클레임을 넣고, 부족분은 긴급 발주로 보충한다.",
    },
    "UNRESOLVED_CRITICAL": {
        "title": "미해결 장애 이관 및 담당자 확인",
        "owner": "차기 근무 매니저",
        "due_offset_h": "1",
        "runbook": "티켓 담당자에게 연락해 진행 상황을 확인하고, 해결 시각을 기록한다.",
    },
    "HANDOVER_OMISSION": {
        "title": "이월 건 인수 확인",
        "owner": "차기 근무 매니저",
        "due_offset_h": "1",
        "runbook": "이전 근무에서 넘어온 건의 현재 상태를 확인해 인수인계서에 명시한다.",
    },
    "CONTRADICTION": {
        "title": "기록 불일치 확인",
        "owner": "차기 근무 매니저",
        "due_offset_h": "4",
        "runbook": "로그와 티켓/전표 중 어느 쪽이 사실인지 확인하고 기록을 정정한다.",
    },
    "ALERT_UNACKNOWLEDGED": {
        "title": "경보 확인 및 설비 점검",
        "owner": "차기 근무 매니저",
        "due_offset_h": "1",
        "runbook": "경보 원인을 확인하고 조치 결과를 기록한 뒤 확인 처리한다.",
    },
    "DUPLICATE_ENTRY": {
        "title": "이중 입력 정정",
        "owner": "차기 근무 매니저",
        "due_offset_h": "6",
        "runbook": "POS 원장에서 중복 거래를 취소하고 정정 사유를 남긴다.",
    },
    "TIMESTAMP_ANOMALY": {
        "title": "기록 시각 오류 정정",
        "owner": "차기 근무 스태프",
        "due_offset_h": "8",
        "runbook": "단말 시각과 실제 시각을 대조해 기록을 정정한다.",
    },
    "MISSING_STEP": {
        "title": "누락된 마감 절차 보완",
        "owner": "차기 근무 매니저",
        "due_offset_h": "2",
        "runbook": "누락된 절차를 즉시 수행하고 사유를 기록한다.",
    },
}

SEVERITY_TO_PRIORITY = {"critical": "P0", "high": "P1", "medium": "P2", "low": "P3"}


class TemplateProvider:
    """Deterministic Korean narrative — the reference provider for evaluation."""

    name = "template"

    def headline(self, ctx: ShiftContext, findings: list[Discrepancy]) -> str:
        worst = findings[0].severity if findings else None
        site = ctx.meta.get("site", {}).get("name", "매장")
        if worst == "critical":
            return f"{site} 야간 근무 — 즉시 조치가 필요한 항목 {sum(1 for f in findings if f.severity=='critical')}건"
        if worst == "high":
            return f"{site} 야간 근무 — 인계 전 확인이 필요한 항목 {sum(1 for f in findings if f.severity=='high')}건"
        if findings:
            return f"{site} 야간 근무 — 경미한 불일치 {len(findings)}건, 인수인계 가능"
        return f"{site} 야간 근무 — 불일치 없음, 인수인계 준비 완료"

    def action(self, ctx: ShiftContext, item: Discrepancy) -> dict[str, str]:
        play = ACTION_PLAYBOOK.get(item.kind, ACTION_PLAYBOOK["CONTRADICTION"])
        delta = item.metrics.get("delta")
        runbook = play["runbook"]
        if "{delta}" in runbook:
            runbook = runbook.format(delta=fmt_krw(abs(delta)) if delta is not None else "확인된 금액")
        return {
            "title": play["title"],
            "why": item.detail,
            "runbook": runbook,
            "owner": play["owner"],
            "due_offset_h": play["due_offset_h"],
            "priority": SEVERITY_TO_PRIORITY.get(item.severity, "P2"),
        }


class LLMProvider:
    """OpenAI-compatible provider.  Prose only; the verifier still checks it."""

    name = "llm"

    def __init__(self, fallback: NarrativeProvider | None = None):
        self.base = os.environ.get("SHIFTWRIGHT_LLM_BASE", "").rstrip("/")
        self.key = os.environ.get("SHIFTWRIGHT_LLM_KEY", "")
        self.model = os.environ.get("SHIFTWRIGHT_LLM_MODEL", "gpt-4o-mini")
        self.fallback = fallback or TemplateProvider()
        self.last_error = ""
        self.prompt = (PROMPT_DIR / "writer.md").read_text(encoding="utf-8")

    @property
    def enabled(self) -> bool:
        return bool(self.base and self.key)

    def _chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.enabled:
            raise RuntimeError("LLM provider not configured")
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": self.prompt},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
            }
        ).encode()
        request = urllib.request.Request(
            f"{self.base}/chat/completions",
            data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"},
        )
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - operator supplied base
            data = json.loads(response.read())
        return json.loads(data["choices"][0]["message"]["content"])

    def headline(self, ctx: ShiftContext, findings: list[Discrepancy]) -> str:
        try:
            out = self._chat(
                {
                    "task": "headline",
                    "shift": ctx.meta.get("shift", {}),
                    "findings": [f.to_dict() for f in findings[:5]],
                }
            )
            return str(out.get("headline") or self.fallback.headline(ctx, findings))
        except (RuntimeError, urllib.error.URLError, KeyError, ValueError, json.JSONDecodeError) as exc:
            self.last_error = str(exc)
            return self.fallback.headline(ctx, findings)

    def action(self, ctx: ShiftContext, item: Discrepancy) -> dict[str, str]:
        base = self.fallback.action(ctx, item)
        try:
            out = self._chat({"task": "action", "finding": item.to_dict(), "playbook": base})
            merged = dict(base)
            for key in ("title", "why", "runbook"):
                if isinstance(out.get(key), str) and out[key].strip():
                    merged[key] = out[key].strip()
            return merged
        except (RuntimeError, urllib.error.URLError, KeyError, ValueError, json.JSONDecodeError) as exc:
            self.last_error = str(exc)
            return base


def default_provider() -> NarrativeProvider:
    provider = LLMProvider()
    return provider if provider.enabled else TemplateProvider()
