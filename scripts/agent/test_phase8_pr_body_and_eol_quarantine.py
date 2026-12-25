"""Offline regression tests for PR-body limits and permanent model quarantine."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from team_budget import (
    ProviderQuotaLedger,
    RouteQuotaState,
    classify_permanent_route_error,
    compact_pull_request_body,
    load_provider_health_cache,
    save_provider_health_cache,
)


class Phase8PrBodyAndEolQuarantineTests(unittest.TestCase):
    def test_oversized_pr_body_preserves_review_sections_and_stays_within_limit(self):
        report = (
            "# AI Team Execution Report\n\n"
            "## Summary\nA bounded implementation completed successfully.\n\n"
            "## Changed files\n- scripts/agent/health_ping.py\n"
            "- scripts/agent/test_health_ping.py\n\n"
            "## Completed tasks\n- Added the health ping implementation.\n\n"
            "## Remaining tasks\n- Human review of the draft PR.\n\n"
            "## Verbose audit\n" + ("large diagnostic payload " * 6000)
        )
        note = "Full TASK_STATUS_REPORT.md is uploaded in Artifacts: run 51837687361."
        compacted = compact_pull_request_body(report, max_chars=50000, artifact_note=note)

        self.assertLessEqual(len(compacted), 50000)
        self.assertIn("AI Team Execution Report", compacted)
        self.assertIn("scripts/agent/health_ping.py", compacted)
        self.assertIn("scripts/agent/test_health_ping.py", compacted)
        self.assertIn("Completed tasks", compacted)
        self.assertIn("Remaining tasks", compacted)
        self.assertIn("uploaded in Artifacts", compacted)

    def test_permanent_provider_errors_are_quarantined_immediately(self):
        cases = (
            ("HTTP 410 Gone: model end of life", "HTTP_410_EOL"),
            ("404 Not Found: model not found", "HTTP_404_MODEL_NOT_FOUND"),
            ("400 WebSocket bidiGenerateContent is unsupported", "HTTP_400_WEBSOCKET_ONLY"),
        )
        for message, expected_code in cases:
            with self.subTest(message=message):
                route = RouteQuotaState(
                    route_id="provider/model",
                    provider="provider",
                    model="model",
                    quality_tier=2,
                )
                ledger = ProviderQuotaLedger([route])
                self.assertEqual(classify_permanent_route_error(message), expected_code)
                ledger.record_call(
                    route.route_id,
                    success=False,
                    error_code=expected_code,
                    transient_failure=False,
                )
                self.assertFalse(ledger.can_start_request(route.route_id))
                self.assertTrue(route.quarantined)
                self.assertTrue(route.quarantine_reason.startswith("Permanent unavailable:"))

    def test_permanent_quarantine_survives_health_cache_reload(self):
        route = RouteQuotaState(
            route_id="provider/model",
            provider="provider",
            model="model",
            quality_tier=2,
        )
        sibling = RouteQuotaState(
            route_id="provider/healthy-model",
            provider="provider",
            model="healthy-model",
            quality_tier=2,
        )
        ledger = ProviderQuotaLedger([route, sibling])
        ledger.record_call(
            route.route_id,
            success=False,
            error_code=classify_permanent_route_error("410 Gone: end of life"),
            transient_failure=False,
        )

        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "provider_health_cache.json"
            save_provider_health_cache(cache_path, ledger)
            restored_route = RouteQuotaState(
                route_id="provider/model",
                provider="provider",
                model="model",
                quality_tier=2,
            )
            restored_sibling = RouteQuotaState(
                route_id="provider/healthy-model",
                provider="provider",
                model="healthy-model",
                quality_tier=2,
            )
            restored_ledger = ProviderQuotaLedger([restored_route, restored_sibling])
            restored = load_provider_health_cache(cache_path, restored_ledger)

        self.assertEqual(restored, ["provider/model"])
        self.assertTrue(restored_route.quarantined)
        self.assertIn("HTTP 410", restored_route.quarantine_reason)
        self.assertFalse(restored_ledger.can_start_request("provider/model"))
        self.assertEqual(
            [item.route_id for item in restored_ledger.rank_for_layer("worker_team")],
            ["provider/healthy-model"],
        )


if __name__ == "__main__":
    unittest.main()
