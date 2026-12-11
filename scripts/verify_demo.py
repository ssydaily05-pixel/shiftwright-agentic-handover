"""Headless verification of the static demo.

Serves docs/ on a loopback port, opens it in headless Chromium, runs a scenario in
both modes (browser engine and recorded Python trace), asserts what a reviewer must
see, and writes screenshots into docs/assets/.

    python3 scripts/verify_demo.py

Requires: pip install playwright && python3 -m playwright install chromium
(the headless shell is enough).
"""
from __future__ import annotations

import json
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
ASSETS = DOCS / "assets"
PORT = 8899

FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}{(' — ' + detail) if detail else ''}")
    if not condition:
        FAILURES.append(name)


def serve() -> ThreadingHTTPServer:
    handler = partial(SimpleHTTPRequestHandler, directory=str(DOCS))
    server = ThreadingHTTPServer(("127.0.0.1", PORT), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> int:
    from playwright.sync_api import sync_playwright

    ASSETS.mkdir(parents=True, exist_ok=True)
    server = serve()
    console_errors: list[str] = []
    page_errors: list[str] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1500, "height": 1000}, device_scale_factor=1)
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))

        page.goto(f"http://127.0.0.1:{PORT}/", wait_until="load")
        page.wait_for_timeout(700)

        check("scenario list rendered", page.locator("#scenario-list button").count() == 26,
              f"{page.locator('#scenario-list button').count()} items")
        check("pipeline has 5 agents", page.locator(".node").count() == 5)
        check("header shows eval stats", page.locator(".stat").count() >= 5)
        check("eval table rendered", page.locator("#eval-table tbody tr").count() == 26)

        # --- browser engine run on the urgent scenario (S15)
        page.click("#scenario-list button[data-id='S15']")
        page.wait_for_timeout(200)
        page.click("#btn-run")
        page.wait_for_function("document.querySelectorAll('.tstep').length >= 6", timeout=20000)
        page.wait_for_timeout(900)

        steps = page.locator(".tstep").count()
        check("trace steps recorded", steps >= 6, f"{steps} steps")
        status = page.locator("#runbar-status").inner_text()
        check("run finished with a verdict", "검증 통과" in status or "이관" in status, status)
        body = page.locator("#panel").inner_text()
        check("handover document rendered", "교대 요약" in body and "우선 조치" in body)
        check("handover lists the critical alert", "AL-2210" in body or "냉장" in body)

        page.screenshot(path=str(ASSETS / "01-run-browser-engine.png"), full_page=False)
        page.locator(".workspace").screenshot(path=str(ASSETS / "02-handover-panel.png"))

        # --- findings tab
        page.click("#tabs button[data-tab='findings']")
        page.wait_for_timeout(250)
        findings_text = page.locator("#panel").inner_text()
        check("findings table shows rows", "ALERT_UNACKNOWLEDGED" in findings_text or "불일치" in findings_text)
        page.locator(".workspace").screenshot(path=str(ASSETS / "03-findings-panel.png"))

        # --- verification tab
        page.click("#tabs button[data-tab='verification']")
        page.wait_for_timeout(250)
        verify_text = page.locator("#panel").inner_text()
        check("verification claims rendered", "pass" in verify_text)
        page.locator(".workspace").screenshot(path=str(ASSETS / "04-verification-panel.png"))

        # --- evidence chip jumps to raw log
        page.click("#tabs button[data-tab='handover']")
        page.wait_for_timeout(200)
        chips = page.locator("#panel .ev")
        check("evidence chips rendered", chips.count() > 0, f"{chips.count()} chips")
        if chips.count():
            chips.first.click()
            page.wait_for_timeout(300)
            check("evidence click opens the log", page.locator("table.log").count() == 1)
            page.locator(".workspace").screenshot(path=str(ASSETS / "05-evidence-jump.png"))

        # --- adversarial scenario, ground-truth comparison
        page.click("#truth-toggle")
        page.click("#scenario-list button[data-id='S20']")
        page.wait_for_timeout(200)
        page.click("#btn-run")
        page.wait_for_function("document.querySelectorAll('.tstep').length >= 8", timeout=20000)
        page.wait_for_timeout(600)
        page.click("#tabs button[data-tab='verification']")
        page.wait_for_timeout(300)
        adv_text = page.locator("#panel").inner_text()
        check("adversarial run shows a rewrite", page.locator("#runbar-metrics").inner_text().find("재작성 2") >= 0,
              page.locator("#runbar-metrics").inner_text())
        check("adversarial verification ends in pass", "pass" in adv_text)
        page.locator(".workspace").screenshot(path=str(ASSETS / "06-adversarial-rewrite.png"))

        # --- recorded Python trace
        page.click("#scenario-list button[data-id='S16']")
        page.wait_for_timeout(200)
        page.click("#btn-recorded")
        page.wait_for_function("document.querySelectorAll('.tstep').length >= 6", timeout=20000)
        page.wait_for_timeout(700)
        check("recorded trace labelled", "Python" in page.locator("#runbar-engine").inner_text(),
              page.locator("#runbar-engine").inner_text())
        page.screenshot(path=str(ASSETS / "07-recorded-trace.png"))

        # --- clean night and refusal
        page.click("#scenario-list button[data-id='S01']")
        page.wait_for_timeout(150)
        page.click("#btn-run")
        page.wait_for_function("document.querySelectorAll('.tstep').length >= 6", timeout=20000)
        page.wait_for_timeout(500)
        check("clean night delivers a verified handover", "검증 통과" in page.locator("#runbar-status").inner_text())

        page.set_viewport_size({"width": 760, "height": 1100})
        page.wait_for_timeout(300)
        page.screenshot(path=str(ASSETS / "08-mobile.png"), full_page=True)
        page.set_viewport_size({"width": 1500, "height": 1000})

        page.goto(f"http://127.0.0.1:{PORT}/#eval", wait_until="load")
        page.wait_for_timeout(400)
        page.locator("#eval").screenshot(path=str(ASSETS / "09-evaluation.png"))

        browser.close()

    server.shutdown()

    check("no page errors", not page_errors, "; ".join(page_errors[:3]))
    check("no console errors", not console_errors, "; ".join(console_errors[:3]))

    summary = {
        "assets": sorted(p.name for p in ASSETS.glob("*.png")),
        "failures": FAILURES,
    }
    (ASSETS / "verification.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
