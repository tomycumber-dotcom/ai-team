"""Tests that Gemini Helium remains the sole central supervisor."""
from __future__ import annotations

import unittest
from unittest.mock import patch

import supervisor_orchestrator as orchestrator


class SupervisorAuthorityTests(unittest.TestCase):
    def test_gemini_helium_success_is_accepted(self):
        with patch.object(orchestrator, "build_plan_with_gemini", return_value='{"objective":"ok"}') as gemini:
            result = orchestrator.build_plan("Inspect the repository.")
        self.assertEqual(result, '{"objective":"ok"}')
        gemini.assert_called_once()

    def test_transient_gemini_outage_retries_without_promoting_another_model(self):
        with (
            patch.object(
                orchestrator,
                "build_plan_with_gemini",
                side_effect=RuntimeError("503 UNAVAILABLE"),
            ) as gemini,
            patch.object(orchestrator.time, "sleep") as sleep,
        ):
            with self.assertRaisesRegex(RuntimeError, "will not transfer its authority"):
                orchestrator.build_plan("Inspect the repository.")
        self.assertEqual(gemini.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_non_transient_gemini_error_is_not_retried(self):
        with patch.object(
            orchestrator,
            "build_plan_with_gemini",
            side_effect=RuntimeError("invalid API key"),
        ) as gemini:
            with self.assertRaisesRegex(RuntimeError, "Gemini Helium is unavailable"):
                orchestrator.build_plan("Inspect the repository.")
        gemini.assert_called_once()

    def test_transient_error_classifier(self):
        self.assertFalse(orchestrator.is_transient_provider_error(RuntimeError("invalid API key")))
        self.assertTrue(orchestrator.is_transient_provider_error(RuntimeError("503 UNAVAILABLE")))
        self.assertTrue(orchestrator.is_transient_provider_error(RuntimeError("429 RESOURCE_EXHAUSTED")))


if __name__ == "__main__":
    unittest.main()
