"""Offline Phase 11 regressions for safe grants, Arabic routing, TPM skips, and quota history."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import supervisor_orchestrator as supervisor
from team_budget import (
    ProviderQuotaLedger,
    RouteQuotaState,
    TaskStatusReport,
    load_provider_health_cache,
    save_provider_health_cache,
)


class WorkerGrantNoneRegressionTests(unittest.TestCase):
    def test_fallback_issues_route_bound_grant_without_previous_grant(self):
        class FakeControlPlane:
            def __init__(self):
                self.issued = []
                self.revoked = []

            def delegate(self, **kwargs):
                grant = SimpleNamespace(grant_id="grant-new-route", route_id=kwargs["route_id"])
                self.issued.append(kwargs)
                return grant

            def revoke(self, grant_id):
                self.revoked.append(grant_id)
                return True

        control = FakeControlPlane()
        grant = supervisor.issue_specialist_route_grant(
            control,
            agent_id="impl-health-ping",
            role="worker",
            capabilities={"repo.read"},
            ttl_seconds=600,
            work_type="implementation",
            route_id="fallback-route-b",
            previous_grant=None,
        )
        self.assertEqual(grant.route_id, "fallback-route-b")
        self.assertEqual(control.issued[0]["route_id"], "fallback-route-b")
        self.assertEqual(control.revoked, [])


class ArabicTaskRoutingTests(unittest.TestCase):
    def test_arabic_simple_is_simple_and_security_architecture_stays_complex(self):
        simple, _ = supervisor.classify_task_complexity("مهمة بسيطة: أنشئ ملف اختبار صغير")
        complex_task, _ = supervisor.classify_task_complexity("مهمة أمنية تتعلق بمعمارية النظام والتشفير")
        self.assertEqual(simple, "simple")
        self.assertEqual(complex_task, "complex")

    def test_simple_arabic_task_ranks_tier_one_and_two_before_tier_three(self):
        routes = [
            RouteQuotaState("tier-3", "ProviderC", "model-c", quality_tier=3),
            RouteQuotaState("tier-1", "ProviderA", "model-a", quality_tier=1),
            RouteQuotaState("tier-2", "ProviderB", "model-b", quality_tier=2),
        ]
        fake_ledger = SimpleNamespace(
            rank_for_layer=lambda *args, **kwargs: routes,
        )
        previous_complexity = supervisor.CURRENT_TASK_COMPLEXITY
        previous_ledger = supervisor.QUOTA_LEDGER
        previous_audit = list(supervisor.ORCHESTRATION_AUDIT)
        try:
            supervisor.CURRENT_TASK_COMPLEXITY = "simple"
            supervisor.QUOTA_LEDGER = fake_ledger
            supervisor.ORCHESTRATION_AUDIT.clear()
            ranked = supervisor._rank_routes_for_task("worker_team", work_type="implementation")
            self.assertEqual([item.route_id for item in ranked[:2]], ["tier-2", "tier-1"])
            self.assertEqual(ranked[-1].route_id, "tier-3")
            self.assertTrue(any(item.get("event") == "tier3_deferred" for item in supervisor.ORCHESTRATION_AUDIT))
        finally:
            supervisor.CURRENT_TASK_COMPLEXITY = previous_complexity
            supervisor.QUOTA_LEDGER = previous_ledger
            supervisor.ORCHESTRATION_AUDIT[:] = previous_audit


class TpmRouteSkipTests(unittest.TestCase):
    def test_413_request_too_large_cools_route_and_leaves_other_provider_eligible(self):
        route_a = RouteQuotaState("route-a", "ProviderA", "model-a", quality_tier=2)
        route_b = RouteQuotaState("route-b", "ProviderB", "model-b", quality_tier=2)
        ledger = ProviderQuotaLedger([route_a, route_b])
        error = RuntimeError("HTTP 413 Request too large: rate_limit_exceeded TPM")
        self.assertTrue(supervisor.is_tpm_limit_error(error))
        self.assertTrue(supervisor.is_transient_provider_error(error))
        previous_ledger = supervisor.QUOTA_LEDGER
        try:
            supervisor.QUOTA_LEDGER = ledger
            supervisor._record_route_result("route-a", success=False, error=error)
        finally:
            supervisor.QUOTA_LEDGER = previous_ledger
        self.assertEqual(route_a.last_error, "413_TPM")
        self.assertEqual(route_a.status, "error")
        self.assertGreater(route_a.cooldown_until, 0)
        self.assertTrue(ledger.can_start_request("route-b"))
        eligible = ledger.rank_for_layer("worker_team")
        self.assertIn("route-b", [item.route_id for item in eligible])
        self.assertNotIn("route-a", [item.route_id for item in eligible])


class QuotaHistoryTests(unittest.TestCase):
    def test_run_daily_monthly_counters_cache_and_status_outputs(self):
        route = RouteQuotaState("route-a", "ProviderA", "model-a", quality_tier=2)
        ledger = ProviderQuotaLedger([route])
        ledger.record_call("route-a", tokens_used=120, success=True)
        ledger.record_call("route-a", tokens_used=30, success=False, error_code="413_TPM")
        self.assertEqual((route.tokens_run, route.requests_run), (150, 2))
        self.assertEqual((route.tokens_day, route.requests_day), (150, 2))
        self.assertEqual((route.tokens_month, route.requests_month), (150, 2))
        self.assertEqual(route.last_error, "413_TPM")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "provider_health_cache.json"
            save_provider_health_cache(cache, ledger)
            restored = ProviderQuotaLedger([
                RouteQuotaState("route-a", "ProviderA", "model-a", quality_tier=2)
            ])
            load_provider_health_cache(cache, restored)
            restored_route = restored.routes["route-a"]
            self.assertEqual((restored_route.tokens_day, restored_route.requests_day), (150, 2))
            self.assertEqual((restored_route.tokens_month, restored_route.requests_month), (150, 2))
            self.assertEqual((restored_route.tokens_run, restored_route.requests_run), (0, 0))

            report = TaskStatusReport(
                target_repo="owner/repo",
                branch="phase11-test",
                prompt_summary="Offline quota report test",
                supervisor_route="route-a",
            )
            md_path, json_path = report.write(root, ledger)
            markdown = md_path.read_text(encoding="utf-8")
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertIn("| Route | Provider | Tier | Run | Today (UTC) | Month (UTC) | Status |", markdown)
            self.assertIn("150 tok / 2 req", markdown)
            self.assertIn("not live provider-dashboard quota readings", markdown)
            usage = payload["quota_usage"]["route-a"]
            self.assertEqual(usage["run"], {"tokens": 150, "requests": 2})
            self.assertEqual(usage["daily"]["tokens"], 150)
            self.assertEqual(usage["monthly"]["requests"], 2)
            self.assertEqual(usage["last_error"], "413_TPM")

            saved = json.loads(cache.read_text(encoding="utf-8"))
            saved["routes"][0]["usage_day_utc"] = "2000-01-01"
            saved["routes"][0]["tokens_day"] = 999
            saved["routes"][0]["requests_day"] = 99
            saved["routes"][0]["usage_month_utc"] = "2000-01"
            saved["routes"][0]["tokens_month"] = 999
            saved["routes"][0]["requests_month"] = 99
            cache.write_text(json.dumps(saved), encoding="utf-8")
            reset_ledger = ProviderQuotaLedger([
                RouteQuotaState("route-a", "ProviderA", "model-a", quality_tier=2)
            ])
            load_provider_health_cache(cache, reset_ledger)
            reset_route = reset_ledger.routes["route-a"]
            self.assertEqual((reset_route.tokens_day, reset_route.requests_day), (0, 0))
            self.assertEqual((reset_route.tokens_month, reset_route.requests_month), (0, 0))


if __name__ == "__main__":
    unittest.main()
