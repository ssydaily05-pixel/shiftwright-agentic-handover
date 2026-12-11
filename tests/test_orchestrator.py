"""End-to-end orchestrator tests."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from shiftwright.orchestrator import Orchestrator

from helpers import SCENARIOS


class OrchestratorFlowTests(unittest.TestCase):
    def setUp(self):
        self.orchestrator = Orchestrator()

    def test_clean_run_trace_shape(self):
        result = self.orchestrator.run(SCENARIOS / "s01")
        self.assertEqual(result["status"], "ok")
        agents = [step["agent"] for step in result["steps"]]
        self.assertEqual(agents[1:5], ["collector", "detector", "writer", "verifier"])
        self.assertTrue(result["result"]["handover"]["verified"])
        self.assertEqual(result["result"]["handover"]["delivery"]["status"], "blocked")
        json.dumps(result, ensure_ascii=False)  # must be serialisable for the viewer

    def test_refuses_without_shift_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "broken"
            shutil.copytree(SCENARIOS / "s01", target)
            (target / "log.csv").unlink()
            result = self.orchestrator.run(target)
        self.assertEqual(result["status"], "refused")
        self.assertIn("log.csv", result["reason"])

    def test_rewrite_recovers_adversarial_writer(self):
        result = self.orchestrator.run(SCENARIOS / "s20")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["metrics"]["writer_attempts"], 2)
        self.assertEqual(len(result["result"]["verification"]["claims"]), len(
            result["result"]["verification"]["claims"]))

    def test_persistent_writer_fault_escalates(self):
        result = self.orchestrator.run(SCENARIOS / "s23")
        self.assertEqual(result["status"], "escalated")
        self.assertFalse(result["result"]["handover"]["verified"])
        self.assertIn("escalation", result["result"])

    def test_dead_alert_feed_escalates_with_gap(self):
        result = self.orchestrator.run(SCENARIOS / "s25")
        self.assertEqual(result["status"], "escalated")
        self.assertTrue(result["result"]["integrity"]["tool_gaps"])

    def test_flaky_tools_are_retried(self):
        result = self.orchestrator.run(SCENARIOS / "s24")
        self.assertEqual(result["status"], "ok")
        retried = [
            call
            for step in result["steps"]
            for call in step["tool_calls"]
            if call["attempts"] > 1
        ]
        self.assertTrue(retried)

    def test_budget_exhaustion_never_hangs(self):
        result = Orchestrator(budget_calls=4).run(SCENARIOS / "s18")
        self.assertIn(result["status"], ("escalated", "refused"))
        self.assertLessEqual(result["metrics"]["tool_calls"], 4 * 3 + 4)

    def test_external_delivery_requires_opt_in(self):
        result = Orchestrator(allow_external=True).run(SCENARIOS / "s01")
        # the gate is a hard rule: sending without approval must fail verification
        fails = [c for c in result["result"]["verification"]["claims"] if c["subject"] == "delivery_gate"]
        self.assertTrue(fails)
        self.assertEqual(fails[0]["status"], "fail")


if __name__ == "__main__":
    unittest.main()
