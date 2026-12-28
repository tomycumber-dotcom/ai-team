"""Focused offline regressions for Phase 6B hardening."""
from __future__ import annotations

import json
import tempfile
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import github_app
import github_tools
import run_agent
import smoke_test
import supervisor_orchestrator as supervisor
from config import ModelRoute
from model_classification import classify_model
from permissions import PermissionBroker
from team_budget import ProviderQuotaLedger, RouteQuotaState, repo_map_cache_path, save_repo_map_cache, load_repo_map_cache


class Phase6BTokenScopeTests(unittest.TestCase):
    def _broker(self):
        return github_app.GitHubAppTokenBroker(
            app_id="123", private_key="-----BEGIN PRIVATE KEY-----dummy",
            installation_id="456",
        )

    def test_repository_id_mismatch_fails_closed_and_revokes_token(self):
        broker = self._broker()
        with patch.object(broker, "installed_permissions", return_value={"contents": "write"}), \
             patch.object(broker, "_app_jwt", return_value="app-jwt"), \
             patch.object(broker, "_request", return_value={
                 "token": "temporary-token", "permissions": {"contents": "write"},
                 "repositories": [{"id": 999}],
             }), \
             patch.object(broker, "revoke_installation_token") as revoke:
            with self.assertRaises(github_app.GitHubAppError):
                broker.mint_installation_token({"contents": "write"}, repository_ids=[123])
        revoke.assert_called_once_with("temporary-token")

    def test_unconfirmed_repository_id_fails_closed_and_revokes_token(self):
        broker = self._broker()
        with patch.object(broker, "installed_permissions", return_value={"contents": "write"}), \
             patch.object(broker, "_app_jwt", return_value="app-jwt"), \
             patch.object(broker, "_request", return_value={
                 "token": "temporary-token", "permissions": {"contents": "write"},
             }), \
             patch.object(broker, "revoke_installation_token") as revoke:
            with self.assertRaises(github_app.GitHubAppError):
                broker.mint_installation_token({"contents": "write"}, repository_ids=[123])
        revoke.assert_called_once_with("temporary-token")


class Phase6BPermissionAndDispatchTests(unittest.TestCase):
    def test_review_and_testing_roles_cannot_receive_repo_write(self):
        broker = PermissionBroker("phase6b-test-signing-key-material-0001")
        for work_type in ("review", "testing"):
            with self.subTest(work_type=work_type):
                with self.assertRaises(PermissionError):
                    broker.issue(
                        task_id="task", agent_id="agent", role="specialist",
                        capabilities={"repo.write"}, work_type=work_type, route_id="coder",
                    )

    def test_route_id_is_signed_and_tampering_is_detected(self):
        broker = PermissionBroker("phase6b-test-signing-key-material-0002")
        grant = broker.issue(
            task_id="task", agent_id="agent", role="specialist",
            capabilities={"repo.read"}, work_type="review", route_id="reviewer-route",
        )
        self.assertEqual(grant.route_id, "reviewer-route")
        self.assertTrue(PermissionBroker.verify_signature(grant, broker.public_key))
        self.assertFalse(PermissionBroker.verify_signature(
            replace(grant, route_id="different-route"), broker.public_key
        ))

    def test_parallel_dispatch_rejects_every_mutating_capability(self):
        routes = {
            "route-a": RouteQuotaState("route-a", "ProviderA", "model-a"),
            "route-b": RouteQuotaState("route-b", "ProviderB", "model-b"),
        }
        forbidden = (
            "repo.write", "repo.delete_file", "branch.create", "workflow.dispatch",
            "repository.settings.write", "pull_request.review",
        )
        for capability in forbidden:
            with self.subTest(capability=capability):
                items = [
                    {"route": "route-a", "target_files": ["a.py"], "capabilities": ["repo.read", capability]},
                    {"route": "route-b", "target_files": ["b.py"], "capabilities": ["repo.read"]},
                ]
                self.assertFalse(supervisor.can_parallelize_subtasks(items, routes))


class Phase6BSensitivePathTests(unittest.TestCase):
    def test_runtime_broker_and_local_agent_reject_sensitive_paths(self):
        paths = (
            ".npmrc", ".pypirc", "signing.asc", "backup.gpg", "private.p8",
            "id_ed25519", ".env.local", ".dev.vars", ".netrc", "credentials.json",
            "secrets.json", "id_rsa", "id_ecdsa", "id_dsa", "authorized_keys",
            "known_hosts", "tls.pem", "private.key", "archive.p12", "archive.pfx",
            "release.keystore", "terraform.tfstate", "terraform.tfvars",
            "nested/client_secret.txt", "nested/app_credential.json", ".envproduction", ".git/config",
        )
        for path in paths:
            with self.subTest(path=path):
                with self.assertRaises(PermissionError):
                    github_tools.safe_repo_path(path)
                with self.assertRaises(ValueError):
                    run_agent._relative_safe_path(path)

    def test_ci_guard_contains_matching_sensitive_globs(self):
        guard = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "guard.yml").read_text()
        for pattern in (
            ".env*", ".dev.vars", ".netrc", ".npmrc", ".pypirc",
            "credentials.json", "secrets.json", "id_rsa", "id_ed25519",
            "id_ecdsa", "id_dsa", "authorized_keys", "known_hosts",
            "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "*.tfstate",
            "*.tfvars", "*.asc", "*.gpg", "*.p8", "*secret*", "*credential*",
            ".git/*",
        ):
            with self.subTest(pattern=pattern):
                self.assertIn(pattern, guard)


class SupervisorProviderFailoverTests(unittest.TestCase):
    def test_supervisor_skips_provider_after_402_and_stops_after_next_provider_succeeds(self):
        valid_plan = json.dumps({
            "objective": "offline test",
            "task_type": "implementation",
            "implementation_plan": ["step"],
            "acceptance_criteria": ["criterion"],
            "likely_files": ["file.py"],
            "delegation": [],
            "risks_and_gates": ["none"],
        })
        attempts = []

        class FakeOpenAI:
            def __init__(self, api_key, base_url, **kwargs):
                self.base_url = base_url
                attempts.append(base_url)
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

            def create(self, **kwargs):
                if "explabs" in self.base_url:
                    raise RuntimeError("HTTP 402 card_required")
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=valid_plan))],
                    usage=SimpleNamespace(total_tokens=12),
                )

        def route(provider, model, secret):
            return SimpleNamespace(
                provider=provider, model=model, secret_name=secret,
                base_url=f"https://{provider.casefold()}.invalid/v1",
            )

        routes = [
            ("explabs-primary", route("Explabs", "model-a", "EXPLABS_API_KEY")),
            ("explabs-secondary", route("Explabs", "model-b", "EXPLABS_API_KEY")),
            ("groq-primary", route("Groq", "model-c", "GROQ_API_KEY")),
            ("nvidia-primary", route("NVIDIA", "model-d", "NVIDIA_API_KEY")),
        ]
        with (
            patch.dict(sys.modules, {"openai": SimpleNamespace(OpenAI=FakeOpenAI)}),
            patch.object(supervisor, "_fallback_supervisor_routes", return_value=routes),
            patch.object(supervisor, "provider_secret_value", return_value="mock-secret"),
            patch.object(supervisor, "record_provider_use"),
            patch.object(supervisor, "_record_route_result") as record,
            patch.object(supervisor, "ORCHESTRATION_AUDIT", []),
        ):
            result = supervisor._generate_plan_with_openai_fallback("offline test task")

        self.assertEqual(json.loads(result)["objective"], "offline test")
        self.assertEqual(attempts, [
            "https://explabs.invalid/v1",
            "https://groq.invalid/v1",
        ])
        self.assertEqual(record.call_count, 2)
        self.assertTrue(supervisor.is_provider_auth_or_billing_error(RuntimeError("402 card_required")))


class Phase6BQuotaAccountingTests(unittest.TestCase):
    def test_gemini_planning_failure_is_not_recorded_twice_by_build_plan(self):
        route = RouteQuotaState(
            "gemini:planner", "Gemini", "gemini-test",
            capabilities=("tool_calling",), task_types=("planning",),
        )
        ledger = ProviderQuotaLedger([route])
        def failed_gemini(_task):
            supervisor._record_route_result("gemini:planner", success=False, error=RuntimeError("503"))
            raise RuntimeError("503")
        with patch.object(supervisor, "QUOTA_LEDGER", ledger), \
             patch.object(supervisor, "QUOTA_ROUTE_CATALOG", {"gemini:planner": SimpleNamespace(provider="Gemini", model="gemini-test")}), \
             patch.dict("os.environ", {"GEMINI_API_KEY": "mock-key", "GEMINI_HELIUM_PREFLIGHT_OK": "true"}), \
             patch.object(supervisor, "GEMINI_RETRY_DELAYS", ()), \
             patch.object(supervisor, "build_plan_with_gemini", side_effect=failed_gemini), \
             patch.object(supervisor, "_generate_plan_with_openai_fallback", return_value="{}"), \
             patch.object(supervisor, "_record_route_result", wraps=supervisor._record_route_result) as record:
            supervisor.build_plan("offline test task")
        self.assertEqual(record.call_count, 1)

    def test_gemini_control_loop_503_and_daily_429_are_recorded_once(self):
        for detail, daily in (("503 service unavailable", False), ("429 daily quota exceeded", True)):
            with self.subTest(detail=detail):
                route_id = "gemini:control"
                state = RouteQuotaState(
                    route_id, "Gemini", "gemini-control",
                    capabilities=("tool_calling",), task_types=("planning",),
                )
                ledger = ProviderQuotaLedger([state])
                client = SimpleNamespace(
                    models=SimpleNamespace(generate_content=unittest.mock.Mock(side_effect=RuntimeError(detail)))
                )
                supervisor.reset_provider_usage()
                with patch.object(supervisor, "QUOTA_LEDGER", ledger), \
                     patch.object(supervisor, "QUOTA_ROUTE_CATALOG", {
                         route_id: SimpleNamespace(provider="Gemini", model="gemini-control")
                     }), \
                     patch.object(supervisor, "GEMINI_RETRY_DELAYS", ()), \
                     patch.object(supervisor, "MAX_GEMINI_429_RETRIES", 0), \
                     patch.object(supervisor, "is_transient_provider_error", return_value=True), \
                     patch.object(supervisor, "is_daily_quota_error", return_value=daily), \
                     patch.object(supervisor, "short_retry_delay_seconds", return_value=None), \
                     patch.object(supervisor, "_fallback_supervisor_routes", return_value=[]), \
                     patch.object(supervisor, "_generate_with_openai_fallback", return_value=SimpleNamespace()), \
                     patch.object(supervisor, "save_provider_health_cache"):
                    supervisor.generate_gemini_with_retries(
                        client, model="gemini-control", contents="x", config={}, stage="supervisor control loop"
                    )
                recorded = ledger.routes[route_id]
                self.assertEqual(recorded.requests_used, 1)
                self.assertEqual(recorded.attempts, 1)
                supervisor.reset_provider_usage()
                if daily:
                    self.assertTrue(recorded.quarantined)
                    self.assertEqual(recorded.quarantine_reason, "Daily quota exhausted")
                else:
                    self.assertEqual(recorded.transient_failures, 1)

    def test_run_agent_fallback_failure_and_success_are_reported_once_each(self):
        first = ModelRoute("primary", "ProviderA", "https://a.invalid", "model-a", "A_API_KEY")
        second = ModelRoute("fallback", "ProviderB", "https://b.invalid", "model-b", "B_API_KEY")
        usage = SimpleNamespace(prompt_tokens=3, completion_tokens=2, total_tokens=5)
        response = SimpleNamespace(
            usage=usage, model="model-b",
            choices=[SimpleNamespace(message=SimpleNamespace(content="fallback answer"))],
        )
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=unittest.mock.Mock(return_value=response)
        )))
        run_agent.USAGE.clear()
        self.addCleanup(run_agent.USAGE.clear)
        with patch.dict(run_agent.ROUTES, {"coder": first}, clear=False), \
             patch.dict(run_agent.FALLBACKS, {"coder": (second,)}, clear=False), \
             patch.object(run_agent, "model_client", side_effect=[RuntimeError("offline failure"), client]):
            result = run_agent.ask_role("coder", [{"role": "user", "content": "offline"}])
        self.assertEqual(result, "fallback answer")
        self.assertEqual([row["status"] for row in run_agent.USAGE], ["failed", "success"])
        self.assertEqual(len(run_agent.USAGE), 2)


class Phase6BSmartResumeTests(unittest.TestCase):
    def test_resume_rejects_each_binding_mismatch(self):
        expected = {
            "target_repo": "owner/repo",
            "task_fingerprint": supervisor.normalized_task_fingerprint("  prompt   text "),
            "base_sha": "a" * 40,
            "subtasks": [{"subtask_id": "old", "state": "COMPLETED"}],
        }
        for key, value in (("target_repo", "other/repo"), ("task_fingerprint", "b" * 64), ("base_sha", "c" * 40)):
            payload = dict(expected)
            payload[key] = value
            with self.subTest(key=key):
                rows, ids, warning = supervisor.parse_resume_status_json(
                    json.dumps(payload), target_repo=expected["target_repo"],
                    task_fingerprint=expected["task_fingerprint"], base_sha=expected["base_sha"],
                )
                self.assertEqual(rows, [])
                self.assertEqual(ids, set())
                self.assertIn("WARNING", warning)
                self.assertIn("full execution", warning)

    def test_resume_accepts_only_exact_binding(self):
        payload = {
            "target_repo": "owner/repo",
            "task_fingerprint": supervisor.normalized_task_fingerprint("prompt"),
            "base_sha": "d" * 40,
            "subtasks": [{"subtask_id": "done", "state": "COMPLETED"}],
        }
        rows, ids, warning = supervisor.parse_resume_status_json(
            json.dumps(payload), target_repo="owner/repo",
            task_fingerprint=payload["task_fingerprint"], base_sha="d" * 40,
        )
        self.assertEqual(ids, {"done"})
        self.assertEqual(len(rows), 1)
        self.assertIn("Resume loaded", warning)


class Phase6BClassifierCacheAndRankingTests(unittest.TestCase):
    def test_shared_classifier_excludes_audio_and_all_specialized_families(self):
        markers = (
            "audio", "tts", "whisper", "orpheus", "voice", "transcribe",
            "live-translate", "embedding", "rerank", "guard", "safeguard", "pii", "decider",
        )
        for marker in markers:
            with self.subTest(marker=marker):
                self.assertFalse(classify_model("vendor/" + marker + "-model")[0])
                self.assertTrue(smoke_test.is_non_tool_model("vendor/" + marker + "-model"))
                self.assertFalse(__import__("config")._model_class("vendor/" + marker + "-model")[0])
        config_module = __import__("config")
        audio_route = config_module._route_from_record("audio-route", {
            "provider": "Example", "base_url": "https://example.invalid/v1",
            "model": "vendor/audio-model", "secret_name": "EXAMPLE_API_KEY",
            "capabilities": ["tool_calling"], "task_types": ["planning"],
        })
        self.assertFalse(audio_route.supports_tools)
        self.assertFalse(smoke_test.route_is_preflight_eligible(audio_route))

    def test_repo_map_cache_isolated_by_base_branch(self):
        with tempfile.TemporaryDirectory() as directory:
            main_path = repo_map_cache_path(directory, target_repo="owner/repo", base_branch="main", commit_sha="e" * 40)
            release_path = repo_map_cache_path(directory, target_repo="owner/repo", base_branch="release", commit_sha="e" * 40)
            self.assertNotEqual(main_path, release_path)
            save_repo_map_cache(main_path, target_repo="owner/repo", base_branch="main", commit_sha="e" * 40, summary={"files": ["main.py"]})
            save_repo_map_cache(release_path, target_repo="owner/repo", base_branch="release", commit_sha="e" * 40, summary={"files": ["release.py"]})
            self.assertEqual(load_repo_map_cache(main_path, target_repo="owner/repo", base_branch="main", commit_sha="e" * 40)["files"], ["main.py"])
            self.assertEqual(load_repo_map_cache(release_path, target_repo="owner/repo", base_branch="release", commit_sha="e" * 40)["files"], ["release.py"])
            self.assertIsNone(load_repo_map_cache(main_path, target_repo="owner/repo", base_branch="release", commit_sha="e" * 40))

    def test_adaptive_bonus_is_only_a_final_tie_breaker_after_quality_and_diversity(self):
        high_quality = RouteQuotaState(
            "high", "ProviderHigh", "model-high", capabilities=("tool_calling",),
            task_types=("planning",), quality_tier=3, attempts=10, successes=10,
        )
        lower_quality = RouteQuotaState(
            "low", "ProviderLow", "model-low", capabilities=("tool_calling",),
            task_types=("planning",), quality_tier=2, attempts=10, successes=0,
        )
        ledger = ProviderQuotaLedger([lower_quality, high_quality])
        self.assertEqual(ledger.rank_for_layer("supervisor", work_type="planning", required_capabilities={"tool_calling"})[0].route_id, "high")
        task_match = RouteQuotaState(
            "task-match", "ProviderTask", "model-task", capabilities=("tool_calling",),
            task_types=("planning",), quality_tier=2, attempts=10, successes=0,
        )
        task_miss = RouteQuotaState(
            "task-miss", "ProviderMiss", "model-miss", capabilities=("tool_calling",),
            task_types=("documentation",), quality_tier=2, attempts=10, successes=10,
        )
        task_ledger = ProviderQuotaLedger([task_miss, task_match])
        self.assertEqual(task_ledger.rank_for_layer("supervisor", work_type="planning", required_capabilities={"tool_calling"})[0].route_id, "task-match")
        same = RouteQuotaState("same", "LastProvider", "model-same", capabilities=("tool_calling",), task_types=("planning",), quality_tier=3, attempts=10, successes=10)
        diverse = RouteQuotaState("diverse", "OtherProvider", "model-diverse", capabilities=("tool_calling",), task_types=("planning",), quality_tier=3, attempts=10, successes=0)
        diversity_ledger = ProviderQuotaLedger([same, diverse])
        diversity_ledger.last_provider = "LastProvider"
        self.assertEqual(diversity_ledger.rank_for_layer("supervisor", work_type="planning", required_capabilities={"tool_calling"})[0].route_id, "diverse")


if __name__ == "__main__":
    unittest.main()
