"""Tests for central supervisor planning retries and provider fallbacks."""
from __future__ import annotations

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import supervisor_orchestrator as orchestrator


VALID_PLAN = {
    "objective": "Inspect the repository.",
    "task_type": "read_only_inspection",
    "implementation_plan": ["Read project guidance", "Inspect repository files"],
    "acceptance_criteria": ["No files are changed"],
    "likely_files": ["AGENTS.md", "README.md"],
    "delegation": ["Read-only repository inspection"],
    "risks_and_gates": ["Do not create a pull request"],
}


class SupervisorPlanningRecoveryTests(unittest.TestCase):
    def test_transient_gemini_outage_retries_then_uses_free_fallback(self) -> None:
        gemini_client = SimpleNamespace(
            models=SimpleNamespace(
                generate_content=unittest.mock.Mock(
                    side_effect=RuntimeError("503 UNAVAILABLE: temporary high demand")
                )
            )
        )
        fallback_response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=json.dumps(VALID_PLAN))
                )
            ]
        )
        fallback_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=unittest.mock.Mock(return_value=fallback_response)
                )
            )
        )

        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            patch("google.genai.Client", return_value=gemini_client),
            patch("supervisor_orchestrator.OpenAI", return_value=fallback_client),
            patch("supervisor_orchestrator.time.sleep") as sleep,
        ):
            result = orchestrator.build_plan("Inspect the repository without changing files.")

        self.assertEqual(json.loads(result), VALID_PLAN)
        self.assertEqual(gemini_client.models.generate_content.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        fallback_client.chat.completions.create.assert_called_once()
        self.assertEqual(
            fallback_client.chat.completions.create.call_args.kwargs["model"],
            orchestrator.ROUTES["planner"].model,
        )

    def test_healthy_gemini_does_not_call_fallback(self) -> None:
        response = SimpleNamespace(text=json.dumps(VALID_PLAN))
        gemini_client = SimpleNamespace(
            models=SimpleNamespace(
                generate_content=unittest.mock.Mock(return_value=response)
            )
        )

        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            patch("google.genai.Client", return_value=gemini_client),
            patch("supervisor_orchestrator.OpenAI") as fallback,
        ):
            result = orchestrator.build_plan("Inspect the repository.")

        self.assertEqual(json.loads(result), VALID_PLAN)
        fallback.assert_not_called()

    def test_non_transient_error_is_not_retried(self) -> None:
        self.assertFalse(orchestrator.is_transient_provider_error(RuntimeError("invalid API key")))
        self.assertTrue(orchestrator.is_transient_provider_error(RuntimeError("503 UNAVAILABLE")))
        self.assertTrue(orchestrator.is_transient_provider_error(RuntimeError("429 RESOURCE_EXHAUSTED")))


if __name__ == "__main__":
    unittest.main()
