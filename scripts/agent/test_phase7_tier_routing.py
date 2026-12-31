"""Offline regressions for phase 7 routing, planning fallback, and model-ID cleanup."""
from __future__ import annotations

import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import config
import supervisor_orchestrator as orchestrator


class PhaseSevenRoutingTests(unittest.TestCase):
    def setUp(self):
        self.previous_complexity = orchestrator.CURRENT_TASK_COMPLEXITY
        orchestrator.ORCHESTRATION_AUDIT.clear()
        orchestrator.reset_provider_usage()

    def tearDown(self):
        orchestrator.CURRENT_TASK_COMPLEXITY = self.previous_complexity
        orchestrator.ORCHESTRATION_AUDIT.clear()

    def route(self, provider, model, tier):
        return replace(
            orchestrator.ROUTES["planner"],
            provider=provider,
            model=model,
            quality_tier=tier,
            supports_tools=True,
            capabilities=("planning", "reasoning", "tool_calling", "coding", "code_generation"),
            task_types=("planning", "inspection", "implementation"),
            token_budget=10000,
            request_budget=20,
        )

    def ledger(self):
        return orchestrator.initialize_quota_ledger({
            "tier1": self.route("ProviderOne", "small-model", 1),
            "tier2": self.route("ProviderTwo", "balanced-model", 2),
            "tier3": self.route("ProviderThree", "flagship-model", 3),
        })

    def test_simple_task_prefers_tier2_then_tier1_and_defers_tier3(self):
        complexity, reason = orchestrator.classify_task_complexity(
            "Create a function in one file and add a small test."
        )
        self.assertEqual(complexity, "simple")
        self.assertTrue(reason)
        two_file_complexity, _ = orchestrator.classify_task_complexity(
            "Create two small files and add a simple unit test.",
            ["scripts/agent/helper.py", "scripts/agent/test_helper.py"],
        )
        self.assertEqual(two_file_complexity, "simple")
        self.ledger()
        orchestrator.CURRENT_TASK_COMPLEXITY = complexity

        supervisor = orchestrator._rank_routes_for_task(
            "supervisor", work_type="planning", required_capabilities={"tool_calling"}
        )
        support = orchestrator._rank_routes_for_task(
            "support_team", work_type="inspection", required_capabilities={"tool_calling"}
        )
        worker = orchestrator._rank_routes_for_task(
            "worker_team", work_type="implementation", required_capabilities={"tool_calling"}
        )

        self.assertEqual([state.quality_tier for state in supervisor], [2, 1, 3])
        self.assertEqual([state.quality_tier for state in support], [1, 2])
        self.assertEqual([state.quality_tier for state in worker], [2, 1, 3])
        self.assertTrue(any(event.get("event") == "tier3_deferred" for event in orchestrator.ORCHESTRATION_AUDIT))
        self.assertTrue(any(event.get("event") == "tier3_skipped" for event in orchestrator.ORCHESTRATION_AUDIT))

    def test_simple_task_escalates_to_tier3_when_no_lower_tier_is_available(self):
        orchestrator.initialize_quota_ledger({
            "tier3": self.route("ProviderThree", "flagship-model", 3),
        })
        orchestrator.CURRENT_TASK_COMPLEXITY = "simple"
        ranked = orchestrator._rank_routes_for_task(
            "supervisor", work_type="planning", required_capabilities={"tool_calling"}
        )
        self.assertEqual([state.quality_tier for state in ranked], [3])
        self.assertTrue(any(event.get("event") == "tier3_escalation" for event in orchestrator.ORCHESTRATION_AUDIT))

    def test_complex_task_keeps_tier2_after_tier3(self):
        complexity, reason = orchestrator.classify_task_complexity(
            "Perform a security architecture refactor across several services."
        )
        self.assertEqual(complexity, "complex")
        self.assertIn("security", reason)
        self.ledger()
        orchestrator.CURRENT_TASK_COMPLEXITY = complexity
        ranked = orchestrator._rank_routes_for_task(
            "supervisor", work_type="planning", required_capabilities={"tool_calling"}
        )
        self.assertEqual([state.quality_tier for state in ranked], [3, 2])

    def test_invalid_plan_json_rotates_to_different_provider_and_recovers(self):
        valid_plan = {
            "objective": "Complete the bounded change",
            "task_type": "implementation",
            "implementation_plan": ["Implement the patch"],
            "acceptance_criteria": ["Offline tests pass"],
            "likely_files": ["scripts/agent/example.py"],
            "delegation": ["worker"],
            "risks_and_gates": ["No live model calls in tests"],
        }
        bad_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=Mock(return_value=SimpleNamespace(choices=[
                SimpleNamespace(message=SimpleNamespace(content="This is not JSON"))
            ]))
        )))
        good_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=Mock(return_value=SimpleNamespace(choices=[
                SimpleNamespace(message=SimpleNamespace(
                    content="Plan follows:\n" + chr(96) * 3 + "json\n" + json.dumps(valid_plan) + "\n" + chr(96) * 3 + "\n"
                ))
            ]))
        )))
        routes = [
            ("route-a", self.route("ProviderA", "model-a", 2)),
            ("route-b", self.route("ProviderB", "model-b", 2)),
        ]
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=routes),
            patch("openai.OpenAI", side_effect=[bad_client, good_client]),
            patch.object(orchestrator, "provider_secret_value", return_value="mocked-key"),
        ):
            result = orchestrator._generate_plan_with_openai_fallback("Implement a small change.")

        self.assertEqual(json.loads(result)["objective"], valid_plan["objective"])
        self.assertEqual(bad_client.chat.completions.create.call_count, 1)
        self.assertEqual(good_client.chat.completions.create.call_count, 1)
        failures = [
            event for event in orchestrator.ORCHESTRATION_AUDIT
            if event.get("event") == "supervisor_route_failed"
        ]
        successes = [
            event for event in orchestrator.ORCHESTRATION_AUDIT
            if event.get("event") == "supervisor_route_succeeded"
        ]
        self.assertEqual(failures[0]["provider"], "ProviderA")
        self.assertEqual(successes[0]["provider"], "ProviderB")

    def test_json_extractor_handles_balanced_object_with_braces_in_strings(self):
        raw = 'Prefix text {"objective":"literal } brace", "nested":{"ok":true}} trailing text'
        extracted = orchestrator._strip_json_fence(raw)
        self.assertEqual(json.loads(extracted)["objective"], "literal } brace")

    def test_model_list_removes_zero_width_and_format_characters(self):
        raw = "\u200bgemini-2.5-flash\u200c , minimax/minimax-m3.1-flash\u200d , \ufeffliquid/lfm3-1.7b:free "
        parsed = config._split_model_list(raw, "TEST_MODELS")
        self.assertEqual(parsed, [
            "gemini-2.5-flash",
            "minimax/minimax-m3.1-flash",
            "liquid/lfm3-1.7b:free",
        ])


if __name__ == "__main__":
    unittest.main()
