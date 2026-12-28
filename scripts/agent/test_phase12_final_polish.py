"""Offline regression tests for Phase 12 orchestration polish."""
from __future__ import annotations

import unittest

import supervisor_orchestrator as supervisor
import run_agent


class SimpleSpecialistTurnCapTests(unittest.TestCase):
    def test_simple_task_cap_is_eight_and_never_increases_global_limit(self):
        self.assertEqual(run_agent.configured_max_coder_turns("8"), min(8, run_agent.MAX_CODER_TURNS))
        self.assertEqual(run_agent.configured_max_coder_turns("999"), run_agent.MAX_CODER_TURNS)
        self.assertEqual(run_agent.configured_max_coder_turns("invalid"), run_agent.MAX_CODER_TURNS)


class TestingSpecialistVerdictTests(unittest.TestCase):
    def test_narrative_only_testing_report_is_rejected_for_fallback(self):
        ok, reason = supervisor.specialist_attempt_report_gate(
            "testing", "Follow these steps to run tests. The tests should pass.", "a" * 40
        )
        self.assertFalse(ok)
        self.assertIn("missing the required verdict or tested SHA", reason)

    def test_testing_report_requires_real_check_marker_and_exact_head_sha(self):
        sha = "b" * 40
        report = (
            "- python_tests: passed (mocked offline check)\n"
            f"TEST_VERDICT: PASS\nTESTED_SHA: {sha}"
        )
        self.assertTrue(supervisor.specialist_attempt_report_gate("testing", report, sha)[0])
        self.assertFalse(
            supervisor.specialist_attempt_report_gate("testing", report, "c" * 40)[0]
        )

    def test_testing_verdict_and_sha_must_be_the_final_two_lines(self):
        sha = "d" * 40
        report = (
            "- python_tests: passed (mocked offline check)\\n"
            f"TEST_VERDICT: PASS\\nTESTED_SHA: {sha}\\nextra text after verdict"
        )
        ok, reason = supervisor.specialist_attempt_report_gate("testing", report, sha)
        self.assertFalse(ok)
        self.assertIn("at the end", reason)

    def test_testing_specialist_must_have_successful_run_check_audit(self):
        with self.assertRaisesRegex(RuntimeError, "did not execute a successful run_check"):
            run_agent.require_successful_testing_check([])
        run_agent.require_successful_testing_check([{"check": "python_tests", "status": "passed"}])


class TierThreeRoutingAuditDedupeTests(unittest.TestCase):
    def test_same_layer_stage_event_is_recorded_once(self):
        previous = list(supervisor.ORCHESTRATION_AUDIT)
        try:
            supervisor.ORCHESTRATION_AUDIT.clear()
            event = {
                "event": "tier3_deferred",
                "layer": "worker_team",
                "stage": "implementation",
                "reason": "deferred",
            }
            self.assertTrue(supervisor._append_routing_event_once(dict(event)))
            self.assertFalse(supervisor._append_routing_event_once(dict(event)))
            self.assertTrue(supervisor._append_routing_event_once({
                **event, "stage": "review"
            }))
            self.assertEqual(
                sum(item.get("event") == "tier3_deferred" for item in supervisor.ORCHESTRATION_AUDIT),
                2,
            )
        finally:
            supervisor.ORCHESTRATION_AUDIT[:] = previous


if __name__ == "__main__":
    unittest.main()
