"""Parity between the Python reference engine and the browser demo engine.

The static demo runs its own JavaScript port so it works on GitHub Pages with
no server and no API key.  That port is only trustworthy if it agrees with the
reference implementation, so every bundled scenario is executed in both engines
and the findings, run status, verdict and attempt count are compared.

The test is skipped when the optional `quickjs` runtime is not installed
(pip install quickjs); the rest of the suite does not depend on it.
"""
from __future__ import annotations

import json
import pathlib
import unittest

try:  # optional dependency, used only for this cross-engine check
    import quickjs  # type: ignore

    HAS_QUICKJS = True
except Exception:  # pragma: no cover
    HAS_QUICKJS = False

from shiftwright.orchestrator import Orchestrator

from helpers import SCENARIOS

ROOT = pathlib.Path(__file__).resolve().parents[1]
ENGINE = ROOT / "docs" / "engine.js"


def scenario_entry(folder: pathlib.Path) -> dict:
    return {
        "meta": json.loads((folder / "meta.json").read_text(encoding="utf-8")),
        "log": (folder / "log.csv").read_text(encoding="utf-8"),
        "tickets": json.loads((folder / "tickets.json").read_text(encoding="utf-8")),
        "alerts": json.loads((folder / "alerts.json").read_text(encoding="utf-8")),
        "inventory": json.loads((folder / "inventory.json").read_text(encoding="utf-8")),
    }


@unittest.skipUnless(HAS_QUICKJS, "quickjs not installed")
class JsParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = quickjs.Context()
        cls.js.eval("globalThis.performance = { now: function(){ return Date.now(); } };")
        cls.js.eval(ENGINE.read_text(encoding="utf-8"))
        cls.orchestrator = Orchestrator()

    def run_js(self, entry: dict) -> dict:
        self.js.set("ENTRY", json.dumps(entry))
        raw = self.js.eval("JSON.stringify(ShiftwrightEngine.runScenario(JSON.parse(ENTRY)))")
        return json.loads(raw)

    def test_all_scenarios_agree(self):
        for folder in sorted(SCENARIOS.iterdir()):
            if not folder.is_dir():
                continue
            entry = scenario_entry(folder)
            js = self.run_js(entry)
            py = self.orchestrator.run(folder)
            with self.subTest(scenario=entry["meta"]["scenario_id"]):
                self.assertEqual(
                    {(d["kind"], d["target"]) for d in js["result"]["discrepancies"]},
                    {(d["kind"], d["target"]) for d in py["result"]["discrepancies"]},
                )
                self.assertEqual(js["status"], py["status"])
                self.assertEqual(js["result"]["verification"]["verdict"], py["result"]["verification"]["verdict"])
                self.assertEqual(js["metrics"]["writer_attempts"], py["metrics"]["writer_attempts"])

    def test_js_refuses_without_log(self):
        entry = scenario_entry(SCENARIOS / "s01")
        entry["log"] = "event_id,timestamp\n"
        js = self.run_js(entry)
        self.assertEqual(js["status"], "refused")


if __name__ == "__main__":
    unittest.main()
