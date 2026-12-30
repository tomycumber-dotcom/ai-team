"""Regression tests for transient failures in the live model preflight."""
import json
import io
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from smoke_test import (
    PREFLIGHT_RETRY_DELAYS, _rank_supervisor_routes, is_daily_quota_exhaustion,
    is_transient_preflight_failure, main, probe_with_retries,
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
        for marker in (
            "429 daily quota exceeded",
            "EXCEEDED YOUR CURRENT QUOTA",
            "FREE-MODELS-PER-DAY",
            "OPENROUTER_FREE_TIER",
            "X-RATELIMIT-REMAINING': '0",
        ):
            with self.subTest(marker=marker):
                probe = unittest.mock.Mock(return_value=(False, marker))
                result = probe_with_retries(probe, retry_delays=(2, 5, 10))
                self.assertEqual(result, (False, marker))
                probe.assert_called_once()
        sleep.assert_not_called()

    def test_recognizes_current_daily_quota_markers(self):
        for detail in (
            "EXCEEDED YOUR CURRENT QUOTA",
            "FREE-MODELS-PER-DAY",
            "OPENROUTER_FREE_TIER",
            "X-RATELIMIT-REMAINING': '0",
        ):
            with self.subTest(detail=detail):
                self.assertTrue(is_daily_quota_exhaustion(detail))

    def test_supervisor_route_ranking_keeps_generic_tool_routes(self):
        routes = {
            "generic": SimpleNamespace(
                supports_tools=True, capabilities=("coding", "tool_calling"),
                task_types=("implementation",), context_window=100000,
            ),
            "reasoning": SimpleNamespace(
                supports_tools=True, capabilities=("reasoning", "tool_calling", "structured_output"),
                task_types=("architecture",), context_window=64000,
            ),
            "planning": SimpleNamespace(
                supports_tools=True, capabilities=("planning", "reasoning", "tool_calling"),
                task_types=("planning",), context_window=32000,
            ),
        }
        ranked = _rank_supervisor_routes(list(routes), routes)
        self.assertEqual(ranked[0], "planning")
        self.assertIn("reasoning", ranked)
        self.assertIn("generic", ranked)

    def test_missing_gemini_does_not_fail_when_xkiro_tool_route_is_healthy(self):
        route = SimpleNamespace(
            provider="xKiro", model="qwen3-coder-plus", base_url="https://xkiro.invalid/v1",
            secret_name="XKIRO_API_KEY", supports_tools=True, capabilities=("coding", "tool_calling"),
            task_types=("implementation",), context_window=128000,
        )
        with tempfile.TemporaryDirectory() as directory:
            github_env = Path(directory) / "github-env"
            with (
                patch.dict("os.environ", {"GITHUB_ENV": str(github_env), "MODEL_PREFLIGHT_DISCOVERED_LIMIT": "0"}, clear=True),
                patch("smoke_test.configured_model_routes", return_value={"xkiro": route}),
                patch("smoke_test.available_model_routes", return_value={"xkiro": route}),
                patch("smoke_test.provider_secret_value", return_value="test-secret"),
                patch("smoke_test.probe_with_retries", return_value=(True, "tool_call=PASS")),
            ):
                self.assertEqual(main(), 0)
            values = dict(line.split("=", 1) for line in github_env.read_text(encoding="utf-8").splitlines())
        self.assertEqual(json.loads(values["SUPERVISOR_FALLBACK_ROUTE_IDS"]), ["xkiro"])
        self.assertEqual(values["SUPERVISOR_FALLBACK_ROUTE_ID"], "xkiro")
        self.assertEqual(values["GEMINI_HELIUM_PREFLIGHT_OK"], "false")

    def test_minimal_mode_fails_over_after_402_and_stops_at_first_healthy_provider(self):
        def route(provider, model, secret_name, planning=False):
            capabilities = ("planning", "reasoning", "tool_calling") if planning else ("reasoning", "tool_calling")
            task_types = ("planning",) if planning else ("implementation",)
            return SimpleNamespace(
                provider=provider, model=model, base_url="https://api.invalid/v1",
                secret_name=secret_name, supports_tools=True, capabilities=capabilities,
                task_types=task_types, context_window=32000,
            )
        routes = {
            "explabs": route("Explabs", "claude-haiku-5.5", "EXPLABS_API_KEY", planning=True),
            "groq": route("Groq", "llama-tool", "GROQ_API_KEY"),
            "nvidia": route("NVIDIA", "nemotron-tool", "NVIDIA_API_KEY"),
        }
        with tempfile.TemporaryDirectory() as directory:
            github_env = Path(directory) / "github-env"
            output = io.StringIO()
            with (
                patch.dict("os.environ", {"GITHUB_ENV": str(github_env)}, clear=True),
                patch("smoke_test.configured_model_routes", return_value=routes),
                patch("smoke_test.available_model_routes", return_value=routes),
                patch("smoke_test.provider_secret_value", return_value="mock-secret"),
                patch("smoke_test.probe_with_retries", side_effect=[
                    (False, "AuthenticationError: HTTP 402 card_required"),
                    (True, "tool_call=PASS"),
                ]) as probe,
                redirect_stdout(output),
            ):
                self.assertEqual(main("minimal"), 0)
            values = dict(line.split("=", 1) for line in github_env.read_text(encoding="utf-8").splitlines())
        self.assertEqual([call.args[1].model for call in probe.call_args_list], ["claude-haiku-5.5", "llama-tool"])
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(json.loads(values["SUPERVISOR_FALLBACK_ROUTE_IDS"]), ["groq"])
        self.assertIn("UNAVAILABLE | explabs", output.getvalue())
        self.assertIn("healthy_tool_routes=1", output.getvalue())
        self.assertNotIn("nvidia", output.getvalue())

    def test_minimal_mode_fails_only_after_every_provider_was_checked(self):
        def route(provider, model, secret_name, planning=False):
            capabilities = ("planning", "reasoning", "tool_calling") if planning else ("reasoning", "tool_calling")
            task_types = ("planning",) if planning else ("implementation",)
            return SimpleNamespace(
                provider=provider, model=model, base_url="https://api.invalid/v1",
                secret_name=secret_name, supports_tools=True, capabilities=capabilities,
                task_types=task_types, context_window=32000,
            )
        routes = {
            "explabs": route("Explabs", "claude-haiku-5.5", "EXPLABS_API_KEY", planning=True),
            "groq": route("Groq", "llama-tool", "GROQ_API_KEY"),
            "nvidia": route("NVIDIA", "nemotron-tool", "NVIDIA_API_KEY"),
        }
        with tempfile.TemporaryDirectory() as directory:
            github_env = Path(directory) / "github-env"
            output = io.StringIO()
            error = io.StringIO()
            with (
                patch.dict("os.environ", {"GITHUB_ENV": str(github_env)}, clear=True),
                patch("smoke_test.configured_model_routes", return_value=routes),
                patch("smoke_test.available_model_routes", return_value=routes),
                patch("smoke_test.provider_secret_value", return_value="mock-secret"),
                patch("smoke_test.probe_with_retries", side_effect=[
                    (False, "HTTP 402 card_required"),
                    (False, "HTTP 403 forbidden"),
                    (False, "HTTP 503 service unavailable"),
                ]) as probe,
                redirect_stdout(output),
                redirect_stderr(error),
            ):
                self.assertEqual(main("minimal"), 1)
        self.assertEqual(probe.call_count, 3)
        for route_id in routes:
            self.assertIn(f"UNAVAILABLE | {route_id}", output.getvalue())
        self.assertIn("healthy_tool_routes=0", output.getvalue())
        self.assertIn("unavailable_routes=3", output.getvalue())
        self.assertIn("No credentialed route passed", error.getvalue())

    def test_openrouter_daily_quota_skips_remaining_models_for_same_key(self):
        def route(provider, model, secret_name):
            return SimpleNamespace(
                provider=provider, model=model, base_url="https://api.invalid/v1",
                secret_name=secret_name, supports_tools=True,
                capabilities=("tool_calling", "reasoning"), task_types=(), context_window=32000,
            )
        routes = {
            "or-free-a": route("OpenRouter", "free-a", "OPENROUTER_API_KEY"),
            "or-free-b": route("OpenRouter", "free-b", "OPENROUTER_API_KEY"),
            "xkiro": route("xKiro", "coder", "XKIRO_API_KEY"),
        }
        with tempfile.TemporaryDirectory() as directory:
            github_env = Path(directory) / "github-env"
            with (
                patch.dict("os.environ", {"GITHUB_ENV": str(github_env), "MODEL_PREFLIGHT_DISCOVERED_LIMIT": "0"}, clear=True),
                patch("smoke_test.configured_model_routes", return_value=routes),
                patch("smoke_test.available_model_routes", return_value=routes),
                patch("smoke_test.provider_secret_value", return_value="test-secret"),
                patch("smoke_test.probe_with_retries", side_effect=[
                    (False, "Gemini key missing"),
                    (False, "429 FREE-MODELS-PER-DAY"),
                    (True, "tool_call=PASS"),
                ]) as probe,
            ):
                self.assertEqual(main(), 0)
            values = dict(line.split("=", 1) for line in github_env.read_text(encoding="utf-8").splitlines())
        self.assertEqual(probe.call_count, 3)  # First OpenRouter model, xKiro, and Groq; second OpenRouter model was skipped.
        self.assertEqual(json.loads(values["SUPERVISOR_FALLBACK_ROUTE_IDS"]), ["xkiro"])

    def test_non_tool_audio_embedding_and_guard_routes_are_skipped_before_probe(self):
        def route(provider, model, secret_name, supports_tools=True):
            return SimpleNamespace(
                provider=provider, model=model, base_url="https://api.invalid/v1",
                secret_name=secret_name, supports_tools=supports_tools,
                capabilities=("tool_calling", "reasoning"), task_types=(), context_window=32000,
            )
        routes = {
            "audio": route("Groq", "whisper-large", "GROQ_API_KEY"),
            "embedding": route("NVIDIA", "text-embedding-3", "NVIDIA_API_KEY"),
            "guard": route("Explabs", "safe-guard-model", "EXPLABS_API_KEY", supports_tools=False),
            "healthy": route("xKiro", "coder", "XKIRO_API_KEY"),
        }
        with tempfile.TemporaryDirectory() as directory:
            github_env = Path(directory) / "github-env"
            with (
                patch.dict("os.environ", {"GITHUB_ENV": str(github_env), "MODEL_PREFLIGHT_DISCOVERED_LIMIT": "0"}, clear=True),
                patch("smoke_test.configured_model_routes", return_value=routes),
                patch("smoke_test.available_model_routes", return_value=routes),
                patch("smoke_test.provider_secret_value", return_value="test-secret"),
                patch("smoke_test.probe_with_retries", return_value=(True, "tool_call=PASS")) as probe,
            ):
                self.assertEqual(main("full"), 0)
        self.assertEqual(probe.call_count, 1)  # Only the eligible specialist is probed.
        self.assertEqual(probe.call_args_list[0].args[1].model, "coder")

    def test_daily_429_quarantines_only_the_failing_provider(self):
        def route(provider, model, secret_name):
            return SimpleNamespace(
                provider=provider, model=model, base_url="https://api.invalid/v1",
                secret_name=secret_name, supports_tools=True,
                capabilities=("tool_calling", "reasoning"), task_types=(), context_window=32000,
            )
        routes = {
            "or-shared": route("OpenRouter", "shared-model", "OPENROUTER_API_KEY"),
            "or-second": route("OpenRouter", "second-model", "OPENROUTER_API_KEY"),
            "xkiro-shared": route("xKiro", "shared-model", "XKIRO_API_KEY"),
            "groq": route("Groq", "groq-model", "GROQ_API_KEY"),
        }
        with tempfile.TemporaryDirectory() as directory:
            github_env = Path(directory) / "github-env"
            with (
                patch.dict("os.environ", {"GITHUB_ENV": str(github_env), "MODEL_PREFLIGHT_DISCOVERED_LIMIT": "0"}, clear=True),
                patch("smoke_test.configured_model_routes", return_value=routes),
                patch("smoke_test.available_model_routes", return_value=routes),
                patch("smoke_test.provider_secret_value", return_value="test-secret"),
                patch("smoke_test.probe_with_retries", side_effect=[
                    (False, "429 daily quota exceeded"),
                    (True, "tool_call=PASS"),
                    (True, "tool_call=PASS"),
                ]) as probe,
            ):
                self.assertEqual(main("full"), 0)
                values = dict(line.split("=", 1) for line in github_env.read_text(encoding="utf-8").splitlines())
        specialist_models = [
            call.args[1].model for call in probe.call_args_list
        ]
        self.assertEqual(specialist_models, ["shared-model", "shared-model", "groq-model"])
        self.assertEqual(
            json.loads(values["SUPERVISOR_FALLBACK_ROUTE_IDS"]),
            ["groq", "xkiro-shared"],
        )

    def test_skip_mode_returns_without_any_provider_or_discovery_calls(self):
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("smoke_test.configured_model_routes") as configured,
            patch("smoke_test.available_model_routes") as available,
            patch("smoke_test.provider_secret_value") as secret,
            patch("smoke_test.probe_gemini_helium") as gemini,
            patch("smoke_test.probe_with_retries") as probe,
        ):
            self.assertEqual(main("skip"), 0)
        configured.assert_not_called()
        available.assert_not_called()
        secret.assert_not_called()
        gemini.assert_not_called()
        probe.assert_not_called()

    def test_specialist_probe_uses_sixteen_token_cap(self):
        from smoke_test import probe_specialist
        route = SimpleNamespace(
            provider="xKiro", model="coder", base_url="https://api.invalid/v1",
        )
        tool_call = SimpleNamespace(function=SimpleNamespace(name="confirm_tool"))
        response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[tool_call]))],
            usage=None,
        )
        with patch("smoke_test.OpenAI") as client_type:
            client = client_type.return_value
            client.chat.completions.create.return_value = response
            self.assertTrue(probe_specialist(route, "test-secret")[0])
            self.assertEqual(
                client.chat.completions.create.call_args.kwargs["max_tokens"], 16
            )

    def test_does_not_retry_permanent_configuration_failures(self):
        self.assertFalse(is_transient_preflight_failure("401 invalid API key"))
        self.assertFalse(is_transient_preflight_failure("unknown model name"))

    @patch("time.sleep")
    def test_model_maintenance_and_scheduled_503_fail_without_retry_or_sleep(self, sleep):
        for detail in ("model_maintenance: scheduled maintenance", "503 scheduled maintenance"):
            with self.subTest(detail=detail):
                probe = unittest.mock.Mock(return_value=(False, detail))
                self.assertEqual(probe_with_retries(probe), (False, detail))
                probe.assert_called_once()
        sleep.assert_not_called()

    @patch("time.sleep")
    def test_http_400_404_and_410_are_never_retried(self, sleep):
        for status in (400, 404, 410):
            with self.subTest(status=status):
                detail = f"HTTP {status} invalid model or endpoint"
                probe = unittest.mock.Mock(return_value=(False, detail))
                self.assertEqual(probe_with_retries(probe), (False, detail))
                probe.assert_called_once()
        sleep.assert_not_called()

    @patch("time.sleep")
    def test_full_mode_uses_one_immediate_attempt_without_backoff(self, sleep):
        route = SimpleNamespace(
            provider="xKiro", model="coder", base_url="https://xkiro.invalid/v1",
            secret_name="XKIRO_API_KEY", supports_tools=True,
            capabilities=("planning", "reasoning", "tool_calling"),
            task_types=("planning",), context_window=32000,
        )
        output = io.StringIO()
        with (
            patch.dict("os.environ", {"MODEL_PREFLIGHT_DISCOVERED_LIMIT": "0"}, clear=True),
            patch("smoke_test.configured_model_routes", return_value={"xkiro": route}),
            patch("smoke_test.available_model_routes", return_value={"xkiro": route}),
            patch("smoke_test.provider_secret_value", return_value="mock-secret"),
            patch("smoke_test.probe_specialist", return_value=(False, "503 UNAVAILABLE")) as probe,
            redirect_stdout(output),
        ):
            self.assertEqual(main("full"), 1)
        probe.assert_called_once()
        sleep.assert_not_called()
        self.assertIn("FAIL | xkiro |", output.getvalue())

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
