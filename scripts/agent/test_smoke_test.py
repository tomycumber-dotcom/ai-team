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
        self.assertFalse(is_daily_quota_exhaustion("429 rate limit; retry after 30 seconds"))

    @patch("time.sleep")
    def test_daily_quota_failure_skips_all_retries(self, sleep):
        probe = unittest.mock.Mock(return_value=(False, "429 daily quota exceeded"))
        result = probe_with_retries(probe, retry_delays=(2, 5, 10))
        self.assertEqual(result, (False, "429 daily quota exceeded"))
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


if __name__ == "__main__":
    unittest.main()
