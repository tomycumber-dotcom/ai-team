"""Offline Phase 13 provider-wide daily quota circuit-breaker regressions."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import supervisor_orchestrator as supervisor
from team_budget import ProviderQuotaLedger, RouteQuotaState, load_provider_health_cache, save_provider_health_cache


def make_ledger() -> ProviderQuotaLedger:
    return ProviderQuotaLedger([
        RouteQuotaState("xk-1", "xKiro", "model-one", quality_tier=2),
        RouteQuotaState("xk-2", "xKiro", "model-two", quality_tier=2),
        RouteQuotaState("xk-3", "xKiro", "model-three", quality_tier=1),
        RouteQuotaState("gemini-1", "Gemini", "gemini-model", quality_tier=2),
        RouteQuotaState("groq-1", "Groq", "groq-model", quality_tier=2),
        RouteQuotaState("nvidia-1", "NVIDIA", "nvidia-model", quality_tier=2),
        RouteQuotaState("openrouter-1", "OpenRouter", "or-model", quality_tier=2),
        RouteQuotaState("fmi-1", "FreeModelIn", "fmi-model", quality_tier=2),
    ])


class ProviderDailyQuotaCircuitTests(unittest.TestCase):
    def test_one_xkiro_daily_quota_error_skips_every_xkiro_model(self):
        ledger = make_ledger()
        previous_ledger = supervisor.QUOTA_LEDGER
        previous_audit = list(supervisor.ORCHESTRATION_AUDIT)
        try:
            supervisor.QUOTA_LEDGER = ledger
            supervisor.ORCHESTRATION_AUDIT.clear()
            with tempfile.TemporaryDirectory() as directory, patch.dict(
                os.environ, {"AI_TEAM_CACHE_DIR": directory}
            ):
                supervisor._record_route_result(
                    "xk-1", success=False,
                    error=RuntimeError("429 free_token_quota_exceeded: You've reached today's free-model token quota"),
                )
                cached = json.loads(
                    (Path(directory) / "provider_health_cache.json").read_text(encoding="utf-8")
                )
                self.assertEqual(cached["provider_daily_exhaustion"]["xkiro"], datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        finally:
            supervisor.QUOTA_LEDGER = previous_ledger
            supervisor.ORCHESTRATION_AUDIT[:] = previous_audit
        self.assertTrue(ledger.is_provider_daily_exhausted("xKiro"))
        self.assertFalse(ledger.can_start_request("xk-2"))
        self.assertFalse(ledger.can_start_request("xk-3"))
        ranked = ledger.rank_for_layer("worker_team", work_type="testing")
        ranked_ids = {route.route_id for route in ranked}
        self.assertNotIn("xk-2", ranked_ids)
        self.assertNotIn("xk-3", ranked_ids)
        self.assertTrue({"gemini-1", "groq-1", "nvidia-1", "openrouter-1", "fmi-1"}.issubset(ranked_ids))

    def test_provider_circuit_persists_in_nonsecret_cache_and_resets_next_utc_day(self):
        current = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
        tomorrow = current + timedelta(days=1)
        ledger = make_ledger()
        ledger.mark_provider_daily_exhausted("xKiro", now=current)
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "provider_health_cache.json"
            save_provider_health_cache(cache, ledger)
            payload = json.loads(cache.read_text(encoding="utf-8"))
            self.assertEqual(
                payload["provider_daily_exhaustion"]["xkiro"],
                current.strftime("%Y-%m-%d"),
            )
            restored = make_ledger()
            load_provider_health_cache(cache, restored, now=current)
            self.assertTrue(restored.is_provider_daily_exhausted("XKIRO", now=current))
            next_day = make_ledger()
            load_provider_health_cache(cache, next_day, now=tomorrow)
            self.assertFalse(next_day.is_provider_daily_exhausted("xKiro", now=tomorrow))
            self.assertNotIn("xkiro", next_day.provider_daily_exhaustion)

    def test_other_providers_remain_available_and_simple_fallbacks_are_bounded(self):
        ledger = make_ledger()
        ledger.mark_provider_daily_exhausted("xKiro")
        for provider in ("Gemini", "Groq", "FreeModelIn", "OpenRouter", "NVIDIA"):
            self.assertFalse(ledger.is_provider_daily_exhausted(provider))
        ranked = ledger.rank_for_layer("worker_team", work_type="testing")
        self.assertTrue({"gemini-1", "groq-1", "nvidia-1", "openrouter-1", "fmi-1"}.issubset(
            {route.route_id for route in ranked}
        ))
        catalog = {
            f"route-{index}": RouteQuotaState(
                f"route-{index}", provider, f"model-{index}", quality_tier=2
            )
            for index, provider in enumerate(
                ["ProviderA", "ProviderA", "ProviderB", "ProviderC", "ProviderD",
                 "ProviderE", "ProviderF", "ProviderG", "ProviderH"]
            )
        }
        selected = supervisor._limit_simple_specialist_fallbacks(
            list(catalog), catalog, max_fallbacks=6
        )
        self.assertEqual(len(selected), 7)  # primary + at most six cross-provider fallbacks
        self.assertEqual(len({catalog[item].provider for item in selected}), 7)


class DailyQuotaErrorClassificationTests(unittest.TestCase):
    def test_provider_account_daily_quota_signatures_are_recognized(self):
        for message in (
            "free_token_quota_exceeded",
            "You've reached today's free-model token quota",
            "daily quota exceeded",
            "insufficient_quota",
        ):
            with self.subTest(message=message):
                self.assertTrue(supervisor.is_daily_quota_error(RuntimeError(message)))


if __name__ == "__main__":
    unittest.main()
