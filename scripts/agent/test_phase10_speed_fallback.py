"""Offline Phase 10 regressions: route-bound grants, sticky fallback, and token revocation."""
from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import github_app
import supervisor_orchestrator as supervisor
from team_budget import compact_pull_request_body


class WorkerFallbackGrantTests(unittest.TestCase):
    def test_worker_fallback_issues_fresh_grant_bound_to_new_route(self):
        class FakeControlPlane:
            def __init__(self):
                self.issued = []
                self.revoked = []

            def delegate(self, **kwargs):
                grant = SimpleNamespace(
                    grant_id=f"grant-{kwargs['route_id']}",
                    route_id=kwargs["route_id"],
                )
                self.issued.append((kwargs["route_id"], grant))
                return grant

            def revoke(self, grant_id):
                self.revoked.append(grant_id)
                return True

        control = FakeControlPlane()
        primary = supervisor.issue_specialist_route_grant(
            control, agent_id="worker-1", role="worker", capabilities={"repo.read"},
            ttl_seconds=600, work_type="implementation", route_id="route-a",
        )
        fallback = supervisor.issue_specialist_route_grant(
            control, agent_id="worker-1", role="worker", capabilities={"repo.read"},
            ttl_seconds=600, work_type="implementation", route_id="route-b",
            previous_grant=primary,
        )
        self.assertEqual(control.revoked, ["grant-route-a"])
        self.assertEqual([route for route, _ in control.issued], ["route-a", "route-b"])
        self.assertEqual(fallback.route_id, "route-b")
        self.assertNotEqual(primary.grant_id, fallback.grant_id)


class StickySupervisorRouteTests(unittest.TestCase):
    def test_round_two_starts_on_successful_fallback_without_retrying_failed_route(self):
        route_a = replace(supervisor.ROUTES["planner"], provider="ProviderA", model="primary")
        route_b = replace(supervisor.ROUTES["planner"], provider="ProviderB", model="backup")
        failed_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=Mock(side_effect=RuntimeError("503 UNAVAILABLE"))
        )))
        def successful_client():
            response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content="fallback completed", tool_calls=[]
            ))])
            return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
                create=Mock(return_value=response)
            )))
        backup_first = successful_client()
        backup_second = successful_client()
        previous_active = supervisor.ACTIVE_SUPERVISOR_ROUTE_ID
        previous_failed = set(supervisor.FAILED_SUPERVISOR_ROUTE_IDS)
        previous_usage = {key: dict(value) for key, value in supervisor.PROVIDER_USAGE.items()}
        try:
            supervisor.ACTIVE_SUPERVISOR_ROUTE_ID = None
            supervisor.FAILED_SUPERVISOR_ROUTE_IDS.clear()
            supervisor.PROVIDER_USAGE.clear()
            with (
                patch.object(supervisor, "QUOTA_LEDGER", None),
                patch.object(supervisor, "QUOTA_ROUTE_CATALOG", {}),
                patch.object(supervisor, "_fallback_supervisor_routes", return_value=[
                    ("route-a", route_a), ("route-b", route_b),
                ]),
                patch("openai.OpenAI", side_effect=[failed_client, backup_first, backup_second]),
                patch.object(supervisor, "provider_secret_value", return_value="mock-key"),
            ):
                first = supervisor._generate_with_openai_fallback([], {}, "supervisor control loop")
                second = supervisor._generate_with_openai_fallback([], {}, "supervisor control loop")
            self.assertIn("fallback completed", first.text)
            self.assertIn("fallback completed", second.text)
            failed_client.chat.completions.create.assert_called_once()
            backup_first.chat.completions.create.assert_called_once()
            backup_second.chat.completions.create.assert_called_once()
            self.assertEqual(supervisor.ACTIVE_SUPERVISOR_ROUTE_ID, "route-b")
            self.assertIn("route-a", supervisor.FAILED_SUPERVISOR_ROUTE_IDS)
        finally:
            supervisor.ACTIVE_SUPERVISOR_ROUTE_ID = previous_active
            supervisor.FAILED_SUPERVISOR_ROUTE_IDS.clear()
            supervisor.FAILED_SUPERVISOR_ROUTE_IDS.update(previous_failed)
            supervisor.PROVIDER_USAGE.clear()
            supervisor.PROVIDER_USAGE.update(previous_usage)


class InstallationTokenRevocationTests(unittest.TestCase):
    def _broker(self):
        broker = object.__new__(github_app.GitHubAppTokenBroker)
        broker._installation_tokens = set()
        broker._pending_revocations = set()
        return broker

    def test_revoke_accepts_opaque_workflow_handoff_installation_token(self):
        broker = self._broker()
        token = "ghs_test_installation_token"  # TEST_FIXTURE: opaque dummy installation token
        broker.api_base = "https://api.github.com"
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read = Mock(return_value=b"{}")
        with patch.object(github_app.urllib.request, "urlopen", return_value=response) as request:
            broker.register_workflow_issued_installation_token(token)
            broker.revoke_installation_token(token)
        request.assert_called_once()
        self.assertNotIn(token, broker._installation_tokens)

    def test_revoke_rejects_app_jwt_even_during_workflow_handoff(self):
        broker = self._broker()
        with self.assertRaises(github_app.GitHubAppError):
            broker.register_workflow_issued_installation_token("header.payload.signature")
        broker.api_base = "https://api.github.com"
        with self.assertRaises(github_app.GitHubAppError):
            broker.revoke_installation_token("header.payload.signature")


class PullRequestBodyLimitTests(unittest.TestCase):
    def test_arabic_utf8_body_is_limited_to_50000_python_characters(self):
        body = "ملخص " * 20000
        compacted = compact_pull_request_body(body, max_chars=50000, artifact_note="التقرير الكامل")
        self.assertLessEqual(len(compacted), 50000)
        self.assertTrue(compacted.endswith("التقرير الكامل"))


if __name__ == "__main__":
    unittest.main()
