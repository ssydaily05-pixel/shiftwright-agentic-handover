"""Verifier tests — the properties that make a handover safe to publish."""
from __future__ import annotations

import copy
import unittest

from shiftwright.agents.verifier import VerifierAgent
from shiftwright.agents.writer import WriterAgent
from shiftwright.provider import TemplateProvider
from shiftwright.rules import detect
from shiftwright.tools import build_runtime

from helpers import load


class VerifierTests(unittest.TestCase):
    def setUp(self):
        self.ctx, raw = load("s16")
        self.runtime = build_runtime(raw["meta"], raw)
        self.runtime.ctx = self.ctx
        self.findings = detect(self.ctx)
        self.writer = WriterAgent(TemplateProvider())
        self.verifier = VerifierAgent()
        self.handover = self.writer.run(self.ctx, self.findings, self.runtime, attempt=1)
        # the shipped S16 handover is deliberately clean; isolate verifier behaviour
        self.handover["meta"]["faults_applied"] = []

    def test_clean_handover_passes(self):
        report = self.verifier.run(self.ctx, self.handover, self.runtime, attempt=1)
        self.assertEqual(report.verdict, "pass", [c.to_dict() for c in report.failures])
        self.assertGreater(report.grounding_rate, 0.9)

    def test_fabricated_number_is_caught(self):
        bad = copy.deepcopy(self.handover)
        bad["summary"]["expected_cash"] += 42_000
        report = self.verifier.run(self.ctx, bad, self.runtime, attempt=1)
        self.assertEqual(report.verdict, "needs_rewrite")
        self.assertTrue(any(c.subject == "summary.expected_cash" for c in report.failures))

    def test_missing_evidence_id_is_caught(self):
        bad = copy.deepcopy(self.handover)
        bad["priority_actions"][0]["evidence"].append("evt-9999")
        report = self.verifier.run(self.ctx, bad, self.runtime, attempt=1)
        self.assertTrue(any("evt-9999" in c.reason for c in report.failures))

    def test_omitted_high_finding_is_caught(self):
        bad = copy.deepcopy(self.handover)
        bad["discrepancies"] = []
        report = self.verifier.run(self.ctx, bad, self.runtime, attempt=1)
        self.assertGreater(len(report.failures), 0)
        self.assertTrue(any(c.kind == "coverage" for c in report.failures))

    def test_second_failure_escalates(self):
        bad = copy.deepcopy(self.handover)
        bad["summary"]["delta"] = 123
        report = self.verifier.run(self.ctx, bad, self.runtime, attempt=2)
        self.assertEqual(report.verdict, "escalate")

    def test_missing_cash_count_is_downgraded_not_invented(self):
        ctx, raw = load("s05")
        runtime = build_runtime(raw["meta"], raw)
        runtime.ctx = ctx
        findings = detect(ctx)
        handover = self.writer.run(ctx, findings, runtime, attempt=1)
        report = self.verifier.run(ctx, handover, runtime, attempt=1)
        self.assertEqual(report.verdict, "pass")
        statuses = {c.subject: c.status for c in report.claims}
        self.assertEqual(statuses["summary.delta"], "downgraded")

    def test_unverified_number_without_count_fails(self):
        ctx, raw = load("s05")
        runtime = build_runtime(raw["meta"], raw)
        runtime.ctx = ctx
        handover = self.writer.run(ctx, detect(ctx), runtime, attempt=1)
        handover["summary"]["delta"] = 0
        report = self.verifier.run(ctx, handover, runtime, attempt=1)
        self.assertTrue(any(c.subject == "unknown_as_fact" for c in report.failures))


class WriterTests(unittest.TestCase):
    def test_writer_never_sends_without_permission(self):
        ctx, raw = load("s01")
        runtime = build_runtime(raw["meta"], raw)
        runtime.ctx = ctx
        handover = WriterAgent(TemplateProvider()).run(ctx, detect(ctx), runtime, attempt=1)
        self.assertEqual(handover["delivery"]["status"], "blocked")

    def test_all_actions_cite_existing_evidence(self):
        ctx, raw = load("s19")
        runtime = build_runtime(raw["meta"], raw)
        runtime.ctx = ctx
        handover = WriterAgent(TemplateProvider()).run(ctx, detect(ctx), runtime, attempt=1)
        for action in handover["priority_actions"]:
            self.assertTrue(action["evidence"], action["title"])
            for eid in action["evidence"]:
                self.assertIn(eid, ctx.evidence)


if __name__ == "__main__":
    unittest.main()
