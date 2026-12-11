"""Regression gate on the published evaluation numbers.

If a rule or an agent changes such that precision, recall, false alarms or the
verification behaviour degrades, this test fails before the number in the README
can go stale.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))

import run_eval  # noqa: E402


class EvalRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = run_eval.run_all()
        cls.summary = run_eval.summarise(cls.data)

    def test_precision_and_recall(self):
        detection = self.summary["detection"]
        self.assertGreaterEqual(detection["precision"], 0.95)
        self.assertGreaterEqual(detection["recall"], 0.95)
        self.assertGreaterEqual(detection["severity_agreement"], 0.95)

    def test_no_false_alarms_on_clean_nights(self):
        self.assertEqual(self.summary["detection"]["clean_false_alarms"], 0)

    def test_verifier_catches_every_adversarial_writer_fault(self):
        verification = self.summary["verification"]
        self.assertEqual(verification["adversarial_caught"], verification["adversarial_total"])

    def test_refusal_and_escalation_control(self):
        control = self.summary["control"]
        self.assertTrue(control["refusal_probe"]["ok"])
        self.assertEqual(control["escalations"], control["expected_escalations"])
        self.assertGreaterEqual(control["status_accuracy"], 0.95)

    def test_written_results_file_matches_repo_state(self):
        published = json.loads((ROOT / "eval" / "results.json").read_text(encoding="utf-8"))
        self.assertEqual(published["summary"]["scenarios"], self.summary["scenarios"])
        self.assertAlmostEqual(
            published["summary"]["detection"]["f1"], self.summary["detection"]["f1"], places=4
        )


if __name__ == "__main__":
    unittest.main()
