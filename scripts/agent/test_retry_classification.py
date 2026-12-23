"""Regression tests for Gemini Helium transient-provider retry classification."""
import unittest

from supervisor_orchestrator import is_transient_provider_error


class ProviderError(Exception):
    def __init__(self, status_code):
        super().__init__(f"provider returned HTTP {status_code}")
        self.status_code = status_code


class TransientProviderClassificationTests(unittest.TestCase):
    def test_matches_preflight_transient_http_statuses(self):
        for status in (408, 429, 500, 502, 503, 504, 529):
            with self.subTest(status=status):
                self.assertTrue(is_transient_provider_error(ProviderError(status)))

    def test_does_not_retry_authentication_or_validation_errors(self):
        for status in (400, 401, 403, 404, 422):
            with self.subTest(status=status):
                self.assertFalse(is_transient_provider_error(ProviderError(status)))

    def test_recognizes_provider_transient_markers(self):
        for marker in ("RESOURCE_EXHAUSTED", "UNAVAILABLE", "DEADLINE_EXCEEDED", "TOO MANY REQUESTS"):
            with self.subTest(marker=marker):
                self.assertTrue(is_transient_provider_error(Exception(marker)))


if __name__ == "__main__":
    unittest.main()
