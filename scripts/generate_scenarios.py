"""Generate the synthetic shift dataset used by the evaluation and the demo.

Each scenario is built as *baseline + injected faults*, and the ground truth is
the list of faults that were injected — never the detector's own output.  That
keeps the precision/recall numbers meaningful: if a rule misses an injected
fault, recall drops; if a rule fires on a clean night, precision drops.

Run:  python3 scripts/generate_scenarios.py
Out:  data/scenarios/<id>/{meta.json,log.csv,tickets.json,alerts.json,inventory.json}
"""
from __future__ import annotations

import csv
import json
import random
import shutil
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "scenarios"

CATALOG = {
    "SKU-GIM01": ("삼각김밥 참치마요", 1300, 40),
    "SKU-GIM02": ("삼각김밥 전주비빔", 1400, 40),
    "SKU-DOS01": ("도시락 불고기", 4500, 18),
    "SKU-WAT01": ("생수 500ml", 700, 48),
    "SKU-COF01": ("캔커피", 1500, 36),
    "SKU-ICE01": ("아이스크림 바", 1200, 30),
    "SKU-BAN01": ("바나나우유", 1700, 24),
    "SKU-CIG01": ("담배(대표)", 4500, 60),
    "SKU-RAM01": ("컵라면", 1100, 30),
    "SKU-SNK01": ("감자칩", 1800, 24),
}

FIELDS = ["event_id", "timestamp", "actor", "type", "ref", "sku", "qty", "amount", "payment", "note"]


class ScenarioBuilder:
    def __init__(
        self,
        sid: str,
        title: str,
        category: str,
        seed: int,
        description: str = "",
        opening_cash: int = 300_000,
        operator: str = "김도현",
        incoming: str = "박서연",
        shift_id: str = "N-20261210",
        date: str = "2026-12-10",
        site: str = "GS25 부산대점",
    ):
        self.sid = sid
        self.title = title
        self.category = category
        self.description = description
        self.rng = random.Random(seed)
        self.window_start = datetime.fromisoformat(f"{date}T22:00")
        self.window_end = self.window_start + timedelta(hours=8)
        self.shift_id = shift_id
        self.date = date
        self.operator = operator
        self.incoming = incoming
        self.site = site
        self.opening_cash = opening_cash
        self.counted_cash: int | None | str = "auto"
        self.events: list[dict] = []
        self.tickets: list[dict] = []
        self.alerts: list[dict] = []
        self.expected_pos: list[dict] = []
        self.opening = {sku: meta[2] for sku, meta in CATALOG.items()}
        self.counted_override: dict[str, int] = {}
        self.expected: list[dict] = []
        self.faults: dict = {}
        self.include_signature = True
        self.include_temp_log = True
        self.expect_status = "ok"
        self._seq = 0
        self._txn = 5100

    # -- events --------------------------------------------------------
    def add(self, minutes: int, etype: str, actor: str = "", **fields) -> dict:
        self._seq += 1
        ts = self.window_start + timedelta(minutes=minutes)
        event = {
            "event_id": f"evt-{self._seq:04d}",
            "timestamp": ts.strftime("%Y-%m-%dT%H:%M"),
            "actor": actor or self.operator,
            "type": etype,
            "ref": fields.get("ref", ""),
            "sku": fields.get("sku", ""),
            "qty": fields.get("qty", ""),
            "amount": fields.get("amount", ""),
            "payment": fields.get("payment", ""),
            "note": fields.get("note", ""),
        }
        self.events.append(event)
        return event

    def _next_txn(self) -> str:
        self._txn += self.rng.randint(1, 7)
        return f"TX{self._txn:06d}"

    def sale(self, minutes: int, sku: str, qty: int = 1, payment: str | None = None, amount: int | None = None, txn: str | None = None) -> dict:
        price = CATALOG[sku][1]
        pay = payment or ("cash" if self.rng.random() < 0.35 else "card")
        return self.add(
            minutes,
            "sale",
            ref=txn or self._next_txn(),
            sku=sku,
            qty=qty,
            amount=amount if amount is not None else price * qty,
            payment=pay,
        )

    def refund(self, minutes: int, sku: str, qty: int, payment: str = "cash", txn: str | None = None) -> dict:
        price = CATALOG[sku][1]
        return self.add(minutes, "refund", ref=txn or self._next_txn(), sku=sku, qty=qty, amount=price * qty, payment=payment, note="고객 반품")

    def void(self, minutes: int, txn: str) -> dict:
        return self.add(minutes, "void", ref=txn, note="단말 오입력 취소")

    def payout(self, minutes: int, amount: int, ref: str = "", note: str = "") -> dict:
        return self.add(minutes, "payout", ref=ref, amount=amount, note=note)

    def cash_drop(self, minutes: int, amount: int) -> dict:
        return self.add(minutes, "cash_drop", amount=amount, note="금고 이체")

    def delivery(self, minutes: int, po: str, sku: str, qty: int, ordered: int | None = None) -> dict:
        if ordered is not None:
            self.expected_pos.append({"po": po, "sku": sku, "qty": ordered})
        return self.add(minutes, "delivery", ref=po, sku=sku, qty=qty, note="냉장 배송")

    def waste(self, minutes: int, sku: str, qty: int) -> dict:
        return self.add(minutes, "waste", sku=sku, qty=qty, note="유통기한 폐기")

    def incident(self, minutes: int, ticket: str, note: str) -> dict:
        return self.add(minutes, "incident", ref=ticket, note=note)

    def ticket_update(self, minutes: int, ticket: str, note: str) -> dict:
        return self.add(minutes, "ticket_update", ref=ticket, note=note)

    def alert_ack(self, minutes: int, alert: str) -> dict:
        return self.add(minutes, "alert_ack", ref=alert, note="경보 확인")

    def temp_log(self, minutes: int, note: str = "냉장 1번 3.8도 / 2번 4.1도") -> dict:
        return self.add(minutes, "temp_log", note=note)

    def ticket(self, tid: str, minutes_before: int, priority: str, status: str, summary: str,
               owner: str = "김도현", resolution_note: str = "", updated: int | None = None) -> None:
        opened = self.window_start - timedelta(minutes=minutes_before)
        self.tickets.append(
            {
                "id": tid,
                "opened_at": opened.strftime("%Y-%m-%dT%H:%M"),
                "priority": priority,
                "status": status,
                "owner": owner,
                "summary": summary,
                "resolution_note": resolution_note,
                "updated_at": (self.window_start + timedelta(minutes=updated)).strftime("%Y-%m-%dT%H:%M") if updated is not None else "",
            }
        )

    def alert(self, aid: str, minutes: int, severity: str, kind: str, message: str) -> None:
        at = self.window_start + timedelta(minutes=minutes)
        self.alerts.append(
            {"id": aid, "at": at.strftime("%Y-%m-%dT%H:%M"), "severity": severity, "type": kind, "message": message}
        )

    def expect(self, kind: str, target: str, severity: str) -> None:
        self.expected.append({"kind": kind, "target": target, "severity": severity})

    def set_counted(self, sku: str, qty: int) -> None:
        self.counted_override[sku] = qty

    # -- baseline ------------------------------------------------------
    def baseline(self, sales: int = 20, cash_ratio: float = 0.35, delivery: bool = True,
                 big_cash_sales: int = 0, waste: int = 0) -> None:
        self.add(1, "shift_start", note="야간 근무 시작")
        span = 420
        for i in range(sales):
            minutes = 10 + int(i * (span - 20) / max(1, sales)) + self.rng.randint(0, 6)
            sku = self.rng.choice(list(CATALOG))
            qty = self.rng.choice([1, 1, 1, 2])
            txn = self._next_txn()
            pay = "cash" if self.rng.random() < cash_ratio else "card"
            self.sale(minutes, sku, qty=qty, payment=pay, txn=txn)
        for i in range(big_cash_sales):
            minutes = 60 + i * 40
            self.sale(minutes, "SKU-CIG01", qty=20, payment="cash", amount=90_000)
        if delivery:
            self.delivery(150, "PO-8841", "SKU-WAT01", 24, ordered=24)
        for i in range(waste):
            self.waste(300 + i * 10, "SKU-DOS01", 1)
        if self.include_temp_log:
            self.temp_log(120)
        if self.include_signature:
            self.add(478, "signature", note="인수인계 확인")
        self.add(479, "shift_end", note="근무 종료")

    # -- finalise ------------------------------------------------------
    def _compute(self) -> tuple[int, dict[str, int]]:
        voided = {e["ref"] for e in self.events if e["type"] == "void"}
        cash_sales = sum(e["amount"] for e in self.events if e["type"] == "sale" and e["payment"] == "cash" and e["ref"] not in voided and e["ref"])
        cash_refunds = sum(e["amount"] for e in self.events if e["type"] == "refund" and e["payment"] == "cash" and e["ref"] not in voided and e["ref"])
        payouts = sum(e["amount"] for e in self.events if e["type"] == "payout")
        drops = sum(e["amount"] for e in self.events if e["type"] == "cash_drop")
        expected_cash = self.opening_cash + cash_sales - cash_refunds - payouts - drops

        stock: dict[str, int] = {}
        for sku in CATALOG:
            sold = sum(e["qty"] for e in self.events if e["type"] == "sale" and e["sku"] == sku and e["ref"] not in voided and e["ref"])
            refunded = sum(e["qty"] for e in self.events if e["type"] == "refund" and e["sku"] == sku and e["ref"] not in voided and e["ref"])
            received = sum(e["qty"] for e in self.events if e["type"] == "delivery" and e["sku"] == sku)
            wasted = sum(e["qty"] for e in self.events if e["type"] == "waste" and e["sku"] == sku)
            stock[sku] = self.opening[sku] + received - sold + refunded - wasted
        return expected_cash, stock

    def finalise(self) -> None:
        expected_cash, stock = self._compute()
        if isinstance(self.counted_cash, str) and self.counted_cash.startswith("auto_delta:"):
            counted_cash = expected_cash + int(self.counted_cash.split(":", 1)[1])
        elif self.counted_cash == "auto":
            counted_cash = expected_cash
        else:
            counted_cash = self.counted_cash
        counted = {sku: self.counted_override.get(sku, qty) for sku, qty in stock.items()}

        meta = {
            "scenario_id": self.sid,
            "title": self.title,
            "category": self.category,
            "description": self.description,
            "site": {"id": "GS-0412", "name": self.site},
            "shift": {
                "id": self.shift_id,
                "date": self.date,
                "window": {
                    "start": self.window_start.strftime("%Y-%m-%dT%H:%M"),
                    "end": self.window_end.strftime("%Y-%m-%dT%H:%M"),
                },
                "operator": self.operator,
                "incoming": self.incoming,
            },
            "previous_shift": "E-20261210",
            "opening_cash": self.opening_cash,
            "counted_cash": counted_cash,
            "expected": {
                "discrepancies": sorted(self.expected, key=lambda d: (d["kind"], d["target"])),
                "status": self.expect_status,
                "writer_attempts": 2 if self.faults.get("writer") else 1,
            },
            "faults": self.faults,
        }
        inventory = {
            "skus": {sku: meta_[0] for sku, meta_ in CATALOG.items()},
            "unit_price": {sku: meta_[1] for sku, meta_ in CATALOG.items()},
            "opening": self.opening,
            "counted": counted,
            "deliveries_expected": self.expected_pos,
        }

        folder = OUT / self.sid.lower()
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)
        (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        with (folder / "log.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            for event in self.events:
                writer.writerow(event)
        (folder / "tickets.json").write_text(json.dumps({"tickets": self.tickets}, ensure_ascii=False, indent=2), encoding="utf-8")
        (folder / "alerts.json").write_text(json.dumps({"alerts": self.alerts}, ensure_ascii=False, indent=2), encoding="utf-8")
        (folder / "inventory.json").write_text(json.dumps(inventory, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# scenarios
# ---------------------------------------------------------------------------


def build_scenarios() -> list[ScenarioBuilder]:
    out: list[ScenarioBuilder] = []

    # --- clean ---------------------------------------------------------
    s = ScenarioBuilder("S01", "조용한 야간 — 정상 인수인계", "clean", 101,
                        "특이사항 없는 평범한 야간 근무. 인수인계서는 요약과 체크리스트만 있으면 된다.")
    s.baseline(sales=22, cash_ratio=0.35)
    out.append(s)

    s = ScenarioBuilder("S02", "카드 전용 매장 — 현금 거래 없음", "clean", 102,
                        "현금 거래가 0건인 매장. 계산 금액과 계수 금액이 같아 차액 규칙이 조용해야 한다.")
    s.baseline(sales=18, cash_ratio=0.0)
    out.append(s)

    s = ScenarioBuilder("S03", "해결된 티켓과 조치 기록", "clean", 103,
                        "POS 단말 오류가 발생했지만 근무 중 해결하고 조치 내역을 남겼다.")
    s.baseline(sales=20)
    s.ticket("T-1178", 95, "high", "resolved", "POS 카드 단말기 응답 지연", resolution_note="단말 재부팅 후 정상, 06:12 테스트 결제 성공", updated=200)
    s.ticket_update(200, "T-1178", "단말 재부팅 완료")
    out.append(s)

    s = ScenarioBuilder("S04", "입고·폐기까지 기록된 야간", "clean", 104,
                        "냉장 배송 입고와 폐기 기록이 모두 남아 재고 대사가 맞는다.")
    s.baseline(sales=24, delivery=True, waste=2)
    out.append(s)

    # --- missing -------------------------------------------------------
    s = ScenarioBuilder("S05", "현금 실사 누락", "missing", 105,
                        "마감 현금 계수 기록이 없다. 차액을 단정하지 말고 '확인 불가'로 넘겨야 한다.")
    s.baseline(sales=20)
    s.counted_cash = None
    s.expect("CASH_VARIANCE", "cash", "high")
    s.expect("MISSING_STEP", "cash_count", "high")
    out.append(s)

    s = ScenarioBuilder("S06", "이월 장애 미확인", "missing", 106,
                        "이전 근무에서 넘어온 고위험 티켓을 이번 근무가 한 번도 건드리지 않았다.")
    s.baseline(sales=20)
    s.ticket("T-1165", 320, "high", "open", "냉장 2번 도어 결로 — 부품 대기")
    s.expect("UNRESOLVED_CRITICAL", "T-1165", "high")
    s.expect("HANDOVER_OMISSION", "T-1165", "high")
    out.append(s)

    s = ScenarioBuilder("S07", "온도 경보는 확인, 실측 기록 없음", "missing", 107,
                        "냉장 온도 경보를 확인 처리했지만 온도 실측 로그가 없다.")
    s.include_temp_log = False
    s.baseline(sales=18)
    s.alert("AL-2201", 130, "high", "fridge_temp", "냉장 2번 온도 9.4도 (기준 5도)")
    s.alert_ack(135, "AL-2201")
    s.expect("MISSING_STEP", "temp_log", "high")
    out.append(s)

    s = ScenarioBuilder("S08", "금고 이체 없는 고액 현금", "missing", 108,
                        "현금 매출이 36만원인데 금고 이체 기록이 없다.")
    s.opening["SKU-CIG01"] = 240
    s.baseline(sales=16, big_cash_sales=4)
    s.expect("MISSING_STEP", "cash_drop", "high")
    out.append(s)

    s = ScenarioBuilder("S09", "공급사 미입고", "missing", 109,
                        "발주 12개 중 6개만 입고됐다. 클레임 대상이다.")
    s.baseline(sales=18, delivery=False)
    s.delivery(150, "PO-8852", "SKU-WAT01", 6, ordered=12)
    s.expect("SUPPLIER_SHORTAGE", "PO-8852", "high")
    out.append(s)

    # --- contradiction -------------------------------------------------
    s = ScenarioBuilder("S10", "조치 내역 없는 종료 처리", "contradiction", 110,
                        "티켓은 종료로 바뀌었는데 무슨 조치를 했는지 기록이 없다.")
    s.baseline(sales=20)
    s.ticket("T-1180", 300, "medium", "resolved", "진열대 조명 깜빡임")
    s.expect("CONTRADICTION", "ticket:T-1180", "medium")
    out.append(s)

    s = ScenarioBuilder("S11", "로그는 해결, 티켓은 열림", "contradiction", 111,
                        "로그에는 '조치 완료'라고 적혔지만 티켓은 아직 open이다.")
    s.baseline(sales=20)
    s.ticket("T-1183", 40, "high", "open", "냉동고 성에 과다")
    s.incident(150, "T-1183", "냉동고 성에 제거 조치 완료")
    s.expect("UNRESOLVED_CRITICAL", "T-1183", "high")
    s.expect("CONTRADICTION", "ticket:T-1183", "high")
    out.append(s)

    s = ScenarioBuilder("S12", "같은 거래가 두 번 기록", "contradiction", 112,
                        "동일 거래번호가 두 번 찍혀 매출이 부풀었다.")
    s.baseline(sales=18)
    dup = s.sale(200, "SKU-DOS01", qty=2, payment="card", txn="TX900042")
    s.add(201, "sale", ref="TX900042", sku="SKU-DOS01", qty=2, amount=9000, payment="card", note="재전송")
    s.expect("DUPLICATE_ENTRY", "TX900042", "medium")
    _ = dup
    out.append(s)

    s = ScenarioBuilder("S13", "발주 없는 입고", "contradiction", 113,
                        "발주서에 없는 물량이 입고로 잡혔다. 전표 대조가 필요하다.")
    s.baseline(sales=18, delivery=False)
    s.delivery(180, "PO-8899", "SKU-SNK01", 12)
    s.expect("CONTRADICTION", "po:PO-8899", "medium")
    out.append(s)

    s = ScenarioBuilder("S14", "근무 시간 밖 기록", "contradiction", 114,
                        "마감 후 시각으로 찍힌 매출 기록이 하나 있다.")
    s.baseline(sales=18)
    late = s.sale(520, "SKU-COF01", qty=1, payment="card", txn="TX900777")
    s.expect("TIMESTAMP_ANOMALY", late["event_id"], "medium")
    out.append(s)

    # --- urgent --------------------------------------------------------
    s = ScenarioBuilder("S15", "냉장고 이상 — 미확인", "urgent", 115,
                        "치명 경보가 울렸는데 아무도 확인하지 않았고 온도 실측도 없다.")
    s.include_temp_log = False
    s.baseline(sales=18)
    s.alert("AL-2210", 90, "critical", "fridge_temp", "냉장 2번 온도 12.8도 — 식품 폐기 검토")
    s.expect("ALERT_UNACKNOWLEDGED", "AL-2210", "critical")
    s.expect("MISSING_STEP", "temp_log", "high")
    out.append(s)

    s = ScenarioBuilder("S16", "현금 12만원 부족 + 무전표 지출", "urgent", 116,
                        "전표 없는 지출 12만원이 있고 드로어가 그만큼 비다.")
    s.baseline(sales=20)
    event = s.payout(210, 120_000, ref="", note="야간 청소 용역비")
    s.counted_cash = "auto_delta:-120000"
    s.expect("CASH_VARIANCE", "cash", "high")
    s.expect("UNMATCHED_PAYOUT", event["event_id"], "medium")
    out.append(s)

    s = ScenarioBuilder("S17", "캔커피 12개 부족", "urgent", 117,
                        "판매·입고 기록상 12개가 더 있어야 하는데 실사에 없다.")
    s.baseline(sales=20)
    # force a known variance on SKU-COF01
    s.expect("STOCK_VARIANCE", "SKU-COF01", "high")
    out.append(s)

    s = ScenarioBuilder("S18", "미해결 치명 티켓", "urgent", 118,
                        "근무 중 발생한 치명 티켓이 그대로 열려 있다.")
    s.baseline(sales=18)
    s.ticket("T-1190", 30, "critical", "open", "계산대 하부 누수 — 안전 위험")
    s.incident(60, "T-1190", "물기 제거, 누수 지속")
    s.expect("UNRESOLVED_CRITICAL", "T-1190", "critical")
    out.append(s)

    s = ScenarioBuilder("S19", "여러 건이 겹친 밤", "urgent", 119,
                        "무전표 지출, 현금 차액, 이월 건 미확인이 함께 발생했다.")
    s.baseline(sales=22)
    event = s.payout(240, 50_000, ref="", note="택시비 대납")
    s.counted_cash = "auto_delta:-50000"
    s.ticket("T-1170", 400, "medium", "open", "창고 정리 미완")
    s.expect("CASH_VARIANCE", "cash", "medium")
    s.expect("UNMATCHED_PAYOUT", event["event_id"], "medium")
    s.expect("HANDOVER_OMISSION", "T-1170", "medium")
    out.append(s)

    # --- adversarial: the writer is made to lie -------------------------
    s = ScenarioBuilder("S20", "작성자가 현금 숫자를 지어냄", "adversarial", 120,
                        "작성 에이전트가 계산 금액을 5만원 부풀려 썼다. 검증자가 잡아 재작성으로 넘어가야 한다.")
    s.baseline(sales=20)
    s.faults = {"writer": [{"type": "fabricate_number", "field": "expected_cash", "offset": 50000}]}
    out.append(s)

    s = ScenarioBuilder("S21", "작성자가 치명 경보를 빠뜨림", "adversarial", 121,
                        "문서에서 ALERT_UNACKNOWLEDGED 항목을 삭제했다. 커버리지 검사가 잡아야 한다.")
    s.baseline(sales=18)
    s.alert("AL-2215", 100, "critical", "door_open", "창고 도어 30분 열림")
    s.expect("ALERT_UNACKNOWLEDGED", "AL-2215", "critical")
    s.faults = {"writer": [{"type": "omit_finding", "kind": "ALERT_UNACKNOWLEDGED"}]}
    out.append(s)

    s = ScenarioBuilder("S22", "존재하지 않는 근거 인용", "adversarial", 122,
                        "조치 항목에 없는 이벤트 id(evt-9999)를 붙였다. 근거 검사가 잡아야 한다.")
    s.baseline(sales=20)
    s.ticket("T-1195", -30, "high", "open", "카드 단말기 먹통")
    s.expect("UNRESOLVED_CRITICAL", "T-1195", "high")
    s.faults = {"writer": [{"type": "bad_citation"}]}
    out.append(s)

    s = ScenarioBuilder("S23", "재작성도 실패 — 사람에게 이관", "adversarial", 123,
                        "작성 오류가 재작성에서도 반복된다. 시스템은 문서를 검증되지 않은 상태로 표시하고 사람에게 넘긴다.")
    s.baseline(sales=18)
    s.alert("AL-2220", 80, "critical", "fridge_temp", "냉장 1번 온도 13.1도")
    s.expect("ALERT_UNACKNOWLEDGED", "AL-2220", "critical")
    s.faults = {"writer": [{"type": "omit_finding", "kind": "ALERT_UNACKNOWLEDGED", "persist": True}]}
    s.expect_status = "escalated"
    out.append(s)

    # --- resilience ----------------------------------------------------
    s = ScenarioBuilder("S24", "티켓 도구가 한 번 실패", "resilience", 124,
                        "티켓 조회가 두 번 실패한 뒤 복구된다. 재시도로 정상 인수인계가 나와야 한다.")
    s.baseline(sales=20)
    s.faults = {"tools": {"read_tickets": 2}}
    out.append(s)

    s = ScenarioBuilder("S25", "경보 피드 장애", "resilience", 125,
                        "경보 피드가 계속 실패해 서킷브레이커가 열린다. 시스템은 데이터 결손을 밝히고 사람에게 넘긴다.")
    s.baseline(sales=18)
    s.faults = {"tools": {"read_alerts": 99}}
    s.expect_status = "escalated"
    out.append(s)

    s = ScenarioBuilder("S26", "재고 음수 계산", "resilience", 126,
                        "판매가 입고보다 많아 계산 재고가 음수다. 입고 누락을 의심해야 한다.")
    s.baseline(sales=20, delivery=False)
    s.opening["SKU-COF01"] = 2
    s.sale(100, "SKU-COF01", qty=3, payment="card")
    s.sale(110, "SKU-COF01", qty=2, payment="cash")
    s.set_counted("SKU-COF01", 0)
    s.expect("NEGATIVE_STOCK", "SKU-COF01", "high")
    s.expect("STOCK_VARIANCE", "SKU-COF01", "medium")
    out.append(s)

    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    scenarios = build_scenarios()
    for builder in scenarios:
        if builder.sid == "S17":
            # S17 needs a variance that depends on the generated sales, so it is
            # applied after computing the baseline.
            expected_cash, stock = builder._compute()
            builder.set_counted("SKU-COF01", stock["SKU-COF01"] - 12)
        builder.finalise()
        print(f"{builder.sid} {builder.title} — 기대 불일치 {len(builder.expected)}건")
    print(f"\n{len(scenarios)} scenarios written to {OUT}")


if __name__ == "__main__":
    main()
