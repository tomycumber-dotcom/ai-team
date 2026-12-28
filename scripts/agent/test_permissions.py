"""Tests for task-scoped delegated permissions and GitHub App scopes."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from permissions import PermissionBroker
from github_app import GitHubAppTokenBroker, CAPABILITY_TO_APP_PERMISSION, LOCAL_ONLY_CAPABILITIES
from permissions import SUPERVISOR_CAPABILITIES


class PermissionBrokerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.broker = PermissionBroker("test-signing-key-that-is-long-enough-123")

    def test_coder_gets_only_task_scoped_read_and_write(self) -> None:
        grant = self.broker.issue(
            task_id="TASK_101",
            agent_id="xkiro-coder",
            role="coder",
            capabilities={"repo.discover", "repo.read", "repo.write"},
        )
        self.assertTrue(self.broker.authorize(grant, agent_id="xkiro-coder", capability="repo.write"))
        self.assertFalse(self.broker.authorize(grant, agent_id="other-model", capability="repo.write"))
        self.assertFalse(self.broker.authorize(grant, agent_id="xkiro-coder", capability="repository.settings.write"))

    def test_gemini_can_delegate_any_installed_capability_to_any_role(self) -> None:
        grant = self.broker.issue(
            task_id="TASK_107",
            agent_id="reviewer-model",
            role="reviewer",
            capabilities={
                "repository.settings.write",
                "collaborators.manage",
                "workflow.dispatch",
                "supervisor.config.write",
            },
        )
        self.assertTrue(
            self.broker.authorize(
                grant, agent_id="reviewer-model", capability="repository.settings.write"
            )
        )

    def test_public_verifier_validates_grants_without_private_signing_key(self) -> None:
        grant = self.broker.issue(
            task_id="TASK_108",
            agent_id="reader-model",
            role="reader",
            capabilities={"repo.discover", "repo.read"},
        )
        self.assertTrue(PermissionBroker.verify_signature(grant, self.broker.public_key))
        tampered = type(grant)(
            grant_id=grant.grant_id,
            task_id=grant.task_id,
            agent_id=grant.agent_id,
            role=grant.role,
            capabilities=frozenset({"repo.discover"}),
            expires_at=grant.expires_at,
            signature=grant.signature,
        )
        self.assertFalse(PermissionBroker.verify_signature(tampered, self.broker.public_key))

    def test_gemini_can_define_custom_specialist_role_labels(self) -> None:
        grant = self.broker.issue(
            task_id="TASK_CUSTOM_ROLE",
            agent_id="schema-architect",
            role="database schema architect",
            capabilities={"repo.discover", "repo.read", "repository.settings.read"},
        )
        self.assertEqual(grant.role, "database schema architect")

    def test_malformed_specialist_role_label_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.broker.issue(
                task_id="TASK_102",
                agent_id="unknown-model",
                role="invalid/role",
                capabilities={"repo.read"},
            )

    def test_supervisor_can_revoke_grant(self) -> None:
        grant = self.broker.issue(
            task_id="TASK_103",
            agent_id="reviewer",
            role="reviewer",
            capabilities={"repo.discover", "repo.read"},
        )
        self.assertTrue(self.broker.authorize(grant, agent_id="reviewer", capability="repo.read"))
        self.broker.revoke(grant)
        self.assertFalse(self.broker.authorize(grant, agent_id="reviewer", capability="repo.read"))

    def test_grants_expire(self) -> None:
        grant = self.broker.issue(
            task_id="TASK_104",
            agent_id="reader",
            role="reader",
            capabilities={"repo.read"},
            ttl_seconds=1,
        )
        with patch("permissions.time.time", return_value=grant.expires_at + 1):
            self.assertFalse(self.broker.authorize(grant, agent_id="reader", capability="repo.read"))

    def test_grant_ttl_requires_integer_within_one_to_3600_seconds(self) -> None:
        for ttl in (0, -1, 3601, 1.5, True):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                self.broker.issue(
                    task_id="TASK_BAD_TTL",
                    agent_id="reader",
                    role="reader",
                    capabilities={"repo.read"},
                    ttl_seconds=ttl,
                )

    def test_unknown_and_non_delegable_capabilities_are_rejected(self) -> None:
        with self.assertRaises(PermissionError):
            self.broker.issue(
                task_id="TASK_105",
                agent_id="reader",
                role="reader",
                capabilities={"repository.destroy_everything"},
            )

    def test_audit_records_grant_and_revocation(self) -> None:
        grant = self.broker.issue(
            task_id="TASK_106",
            agent_id="reader",
            role="reader",
            capabilities={"repo.read"},
        )
        self.broker.revoke(grant)
        self.assertEqual([item["event"] for item in self.broker.audit], ["grant_issued", "grant_revoked"])


class GitHubAppScopeTests(unittest.TestCase):
    def test_every_supervisor_capability_has_a_github_permission_mapping_or_local_executor(self) -> None:
        self.assertEqual(
            SUPERVISOR_CAPABILITIES - set(CAPABILITY_TO_APP_PERMISSION) - LOCAL_ONLY_CAPABILITIES,
            frozenset(),
        )

    def test_capability_scope_is_minimal_and_merged(self) -> None:
        broker = GitHubAppTokenBroker(
            app_id="123",
            private_key="-----BEGIN PRIVATE KEY-----\\nnot-a-real-key\\n-----END PRIVATE KEY-----",  # TEST_FIXTURE: dummy PEM key only
            installation_id="456",
        )
        with patch.object(broker, "mint_installation_token", return_value={"token": "test"}) as mint:
            broker.mint_for_capabilities({"repo.read", "pull_request.review"}, repository_names=["repo"])
        self.assertEqual(
            mint.call_args.args[0],
            {"metadata": "read", "contents": "read", "pull_requests": "write"},
        )

    def test_local_test_capability_does_not_expand_github_token(self) -> None:
        broker = GitHubAppTokenBroker(
            app_id="123",
            private_key="-----BEGIN PRIVATE KEY-----\\nnot-a-real-key\\n-----END PRIVATE KEY-----",  # TEST_FIXTURE: dummy PEM key only
            installation_id="456",
        )
        with patch.object(broker, "mint_installation_token", return_value={"token": "test"}) as mint:
            broker.mint_for_capabilities({"repo.read", "checks.run"}, repository_names=["repo"])
        self.assertEqual(
            mint.call_args.args[0],
            {"metadata": "read", "contents": "read"},
        )

    def test_underscoped_installation_token_is_revoked(self) -> None:
        broker = GitHubAppTokenBroker(
            app_id="123",
            private_key="-----BEGIN PRIVATE KEY-----\\nnot-a-real-key\\n-----END PRIVATE KEY-----",  # TEST_FIXTURE: dummy PEM key only
            installation_id="456",
        )
        with (
            patch.object(broker, "installed_permissions", return_value={"contents": "write", "metadata": "read"}),
            patch.object(broker, "_app_jwt", return_value="app-jwt"),
            patch.object(broker, "_request", return_value={
                "token": "under-scoped-token",
                "permissions": {"metadata": "read"},
                "repositories": [{"id": 1, "name": "repo"}],
            }),
            patch.object(broker, "revoke_installation_token") as revoke,
        ):
            with self.assertRaisesRegex(RuntimeError, "unexpected permission scope"):
                broker.mint_installation_token({"contents": "write", "metadata": "read"}, repository_ids=[1])
        revoke.assert_called_once_with("under-scoped-token")

    def test_supervisor_token_requests_only_minimal_permissions_and_one_repository(self) -> None:
        broker = GitHubAppTokenBroker(
            app_id="123",
            private_key="-----BEGIN PRIVATE KEY-----\\nnot-a-real-key\\n-----END PRIVATE KEY-----",  # TEST_FIXTURE: dummy PEM key only
            installation_id="456",
        )
        minimal = {"contents": "write", "metadata": "read"}
        installed = {**minimal, "pull_requests": "write", "issues": "write", "actions": "write"}
        with (
            patch.object(broker, "installed_permissions", return_value=installed),
            patch.object(broker, "_app_jwt", return_value="app-jwt"),
            patch.object(broker, "_request", return_value={
                "token": "root",
                "permissions": minimal,
                "repositories": [{"id": 1, "name": "repo"}],
            }) as request,
        ):
            result = broker.mint_supervisor_token(repository_ids=[1])
        self.assertEqual(result["token"], "root")
        self.assertEqual(result["permissions"], minimal)
        self.assertEqual(
            request.call_args.args,
            ("POST", "/app/installations/456/access_tokens", "app-jwt",
             {"permissions": minimal, "repository_ids": [1]}),
        )

    def test_supervisor_token_works_when_installation_has_only_minimal_permissions(self) -> None:
        broker = GitHubAppTokenBroker(
            app_id="123",
            private_key="-----BEGIN PRIVATE KEY-----\\nnot-a-real-key\\n-----END PRIVATE KEY-----",  # TEST_FIXTURE: dummy PEM key only
            installation_id="456",
        )
        minimal = {"metadata": "read", "contents": "write"}
        with (
            patch.object(broker, "installed_permissions", return_value=minimal),
            patch.object(broker, "_app_jwt", return_value="app-jwt"),
            patch.object(broker, "_request", return_value={
                "token": "root",
                "permissions": minimal,
                "repositories": [{"id": 1, "name": "repo"}],
            }) as request,
        ):
            result = broker.mint_supervisor_token(repository_ids=[1])
        self.assertEqual(result["token"], "root")
        self.assertEqual(result["permissions"], minimal)
        self.assertEqual(
            request.call_args.args[3],
            {"permissions": minimal, "repository_ids": [1]},
        )


if __name__ == "__main__":
    unittest.main()
