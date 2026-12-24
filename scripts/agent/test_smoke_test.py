"""Regression tests for transient failures in the live model preflight."""
import unittest
from unittest.mock import patch

from smoke_test import (
    PREFLIGHT_RETRY_DELAYS, is_daily_quota_exhaustion,
    is_transient_preflight_failure, probe_with_retries,
)


class PreflightRetryTests(unittest.TestCase):
    def test_default_retry_window_allows_provider_capacity_recovery(self):
        self.assertEqual(PREFLIGHT_RETRY_DELAYS, (5, 15, 30))

    def test_recognizes_transient_provider_failures(self):
        for detail in (
            "ServerError: 503 UNAVAILABLE",
            "RateLimitError: 429 TOO MANY REQUESTS",
            "RESOURCE_EXHAUSTED",
            "Connection reset by peer",
        ):
            with self.subTest(detail=detail):
                self.assertTrue(is_transient_preflight_failure(detail))

    def test_daily_quota_exhaustion_is_classified_separately(self):
        self.assertTrue(is_daily_quota_exhaustion("429 daily quota exceeded; requests per day limit reached"))
        for marker in ("EXCEEDED YOUR CURRENT QUOTA", "FREE-MODELS-PER-DAY", "OPENROUTER_FREE_TIER", "X-RATELIMIT-REMAINING': '0'"):
            with self.subTest(marker=marker):
                self.assertTrue(is_daily_quota_exhaustion(marker))
        self.assertFalse(is_daily_quota_exhaustion("429 rate limit; retry after 30 seconds"))

    @patch("time.sleep")
    def test_daily_quota_failure_skips_all_retries(self, sleep):
        for marker in ("429 daily quota exceeded", "EXCEEDED YOUR CURRENT QUOTA", "FREE-MODELS-PER-DAY"):
            with self.subTest(marker=marker):
                probe = unittest.mock.Mock(return_value=(False, marker))
                result = probe_with_retries(probe, retry_delays=(2, 5, 10))
                self.assertEqual(result, (False, marker))
                probe.assert_called_once()
        sleep.assert_not_called()

    def test_does_not_retry_permanent_configuration_failures(self):
        self.assertFalse(is_transient_preflight_failure("401 invalid API key"))
        self.assertFalse(is_transient_preflight_failure("unknown model name"))

    @patch("time.sleep")
    def test_retries_transient_failure_then_accepts_success(self, sleep):
        probe = unittest.mock.Mock(
            side_effect=[
                (False, "ServerError: 503 UNAVAILABLE"),
                (True, "tool_call=PASS"),
            ]
        )
        result = probe_with_retries(probe, retry_delays=(2, 5))
        self.assertEqual(result, (True, "tool_call=PASS"))
        self.assertEqual(probe.call_count, 2)
        sleep.assert_called_once_with(2)

    @patch("time.sleep")
    def test_does_not_retry_permanent_failure(self, sleep):
        probe = unittest.mock.Mock(return_value=(False, "401 invalid API key"))
        result = probe_with_retries(probe, retry_delays=(2, 5))
        self.assertEqual(result, (False, "401 invalid API key"))
        probe.assert_called_once()
        sleep.assert_not_called()

    @patch("time.sleep")
    def test_returns_failure_after_bounded_transient_retries(self, sleep):
        probe = unittest.mock.Mock(return_value=(False, "503 UNAVAILABLE"))
        result = probe_with_retries(probe, retry_delays=(2, 5))
        self.assertEqual(result, (False, "503 UNAVAILABLE"))
        self.assertEqual(probe.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 5])


    @patch("time.sleep")
    def test_openrouter_daily_quota_skips_remaining_free_routes_for_same_key(self, sleep):
        import os
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import Mock

        routes = {
            "or:first": SimpleNamespace(provider="OpenRouter", model="free-model-a", base_url="https://openrouter.ai/api/v1", secret_name="OPENROUTER_API_KEY", supports_tools=True),
            "or:second": SimpleNamespace(provider="OpenRouter", model="free-model-b", base_url="https://openrouter.ai/api/v1", secret_name="OPENROUTER_API_KEY", supports_tools=True),
            "xkiro:third": SimpleNamespace(provider="xKiro", model="coder", base_url="https://api.xkiro.com/v1", secret_name="XKIRO_API_KEY", supports_tools=True),
        }
        with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8") as env_file:
            probe_calls = []
            def probe(_probe, route=None, _secret=None):
                if route is None:
                    return True, "Gemini PASS"
                probe_calls.append(route.model)
                if route.provider == "OpenRouter":
                    return False, "429 FREE-MODELS-PER-DAY"
                return True, "tool_call=PASS"
            with (
                patch.dict(os.environ, {"GITHUB_ENV": env_file.name, "MODEL_ROUTES_JSON": "configured"}),
                patch("smoke_test.probe_gemini_helium", return_value=(True, "Gemini PASS")),
                patch("smoke_test.configured_model_routes", return_value=routes),
                patch("smoke_test.available_model_routes", return_value=routes),
                patch("smoke_test.provider_secret_value", return_value="test-key"),
                patch("smoke_test.probe_with_retries", side_effect=probe),
                patch("smoke_test.route_supports_work_type", return_value=True),
                patch("smoke_test.rank_model_routes", return_value=[]),
            ):
                self.assertEqual(__import__("smoke_test").main(), 0)
            self.assertEqual(probe_calls, ["free-model-a", "coder"])
            with open(env_file.name, encoding="utf-8") as saved_env:
                self.assertEqual(saved_env.read().count("MODEL_ROUTE_HEALTH_JSON="), 1)
            sleep.assert_not_called()

    def test_all_ranked_supervisor_fallback_routes_are_written_to_github_env(self):
        import os
        import tempfile
        from types import SimpleNamespace
        routes = {
            "route-a": SimpleNamespace(provider="xKiro", model="a", base_url="https://a", secret_name="XKIRO_API_KEY", supports_tools=True),
            "route-b": SimpleNamespace(provider="NVIDIA", model="b", base_url="https://b", secret_name="NVIDIA_API_KEY", supports_tools=True),
        }
        with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8") as env_file:
            with (
                patch.dict(os.environ, {"GITHUB_ENV": env_file.name, "MODEL_ROUTES_JSON": "configured"}),
                patch("smoke_test.probe_gemini_helium", return_value=(False, "503 UNAVAILABLE")),
                patch("smoke_test.configured_model_routes", return_value=routes),
                patch("smoke_test.available_model_routes", return_value=routes),
                patch("smoke_test.provider_secret_value", return_value="test-key"),
                patch("smoke_test.probe_with_retries", side_effect=[
                    (False, "503 UNAVAILABLE"),
                    (True, "tool_call=PASS"),
                    (True, "tool_call=PASS"),
                ]),
                patch("smoke_test.route_supports_work_type", return_value=True),
                patch("smoke_test.rank_model_routes", return_value=[("route-a", 10), ("route-b", 9)]),
            ):
                self.assertEqual(__import__("smoke_test").main(), 0)
            with open(env_file.name, encoding="utf-8") as saved_env:
                contents = saved_env.read()
            self.assertIn('SUPERVISOR_FALLBACK_ROUTE_IDS=["route-a", "route-b"]', contents)
            self.assertIn("SUPERVISOR_FALLBACK_ROUTE_ID=route-a", contents)


if __name__ == "__main__":
    unittest.main()
