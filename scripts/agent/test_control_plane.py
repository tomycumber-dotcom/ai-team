"""Tests for supervisor-controlled delegated access lifecycle."""
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from control_plane import SupervisorControlPlane
from permissions import PermissionBroker
from github_app import SUPERVISOR_APP_PERMISSIONS


class FakeGitHubBroker:
    def __init__(self):
        self.minted = []
        self.revoked = []
        self.fail_revocations = set()
        self.requested_repositories = []

    def mint_supervisor_token(self, repository_ids=None, repository_names=None):
        self.requested_repositories.append(("supervisor", repository_ids, repository_names))
        return {
            "token": "root-token",
            "expires_at": "later",
            "permissions": dict(SUPERVISOR_APP_PERMISSIONS),
            "repositories": repository_names,
            "repository_scope_verified": not getattr(self, "fail_repository_verification", False),
        }

    def verify_repository_access(self, token, repository):
        if token != "root-token":
            raise AssertionError("Unexpected supervisor token.")
        if getattr(self, "fail_repository_verification", False):
            raise RuntimeError("repository verification failed")
        return {"repository": repository, "access_verified": True, "default_branch": "main"}

    def mint_for_capabilities(self, capabilities, repository_ids=None, repository_names=None):
        token = "delegated-" + str(len(self.minted) + 1)
        self.minted.append((token, set(capabilities), repository_ids, repository_names))
        return {"token": token}

    def revoke_installation_token(self, token):
        if token in self.fail_revocations:
            raise RuntimeError("temporary revocation failure")
        self.revoked.append(token)


class ControlPlaneTests(unittest.TestCase):
    @patch.dict("os.environ", {"PERMISSION_SIGNING_KEY": "test-control-plane-signing-key-123456"})
    @patch("control_plane.GitHubAppTokenBroker.from_environment")
    def test_delegated_token_is_scoped_and_revoked(self, from_environment):
        fake = FakeGitHubBroker()
        from_environment.return_value = fake
        plane = SupervisorControlPlane("owner/repo")
        self.assertTrue(plane.initialize()["access_verified"])
        self.assertIn(("supervisor", None, ["repo"]), fake.requested_repositories)
        grant = plane.delegate(
            task_id="TASK_201",
            agent_id="model-coder",
            role="coder",
            capabilities={"repo.discover", "repo.read", "repo.write"},
        )
        self.assertEqual(
            plane.authorize(grant.grant_id, agent_id="model-coder", capability="repo.write"),
            "delegated-1",
        )
        self.assertEqual(fake.minted[0][2], None)
        self.assertEqual(fake.minted[0][3], ["repo"])
        with self.assertRaises(PermissionError):
            plane.authorize(grant.grant_id, agent_id="different-model", capability="repo.write")
        plane.revoke(grant.grant_id)
        with self.assertRaises(PermissionError):
            plane.authorize(grant.grant_id, agent_id="model-coder", capability="repo.write")
        plane.close()
        self.assertIn("delegated-1", fake.revoked)
        self.assertIn("root-token", fake.revoked)

    @patch.dict("os.environ", {"PERMISSION_SIGNING_KEY": "test-control-plane-signing-key-123456"})
    @patch("control_plane.GitHubAppTokenBroker.from_environment")
    def test_failed_token_revocation_is_retained_and_close_continues(self, from_environment):
        fake = FakeGitHubBroker()
        from_environment.return_value = fake
        plane = SupervisorControlPlane("owner/repo")
        plane.initialize()
        grant = plane.delegate(
            task_id="TASK_CLEANUP",
            agent_id="worker-one",
            role="reader",
            capabilities={"repo.read"},
        )
        fake.fail_revocations.add("delegated-1")
        self.assertFalse(plane.revoke(grant.grant_id))
        self.assertIn(grant.grant_id, plane._delegations)
        warnings = plane.close()
        self.assertEqual(len(warnings), 1)
        self.assertIn("root-token", fake.revoked)
        self.assertIn(grant.grant_id, plane._delegations)
        fake.fail_revocations.clear()
        self.assertEqual(plane.close(), [])
        self.assertNotIn(grant.grant_id, plane._delegations)
        self.assertEqual(fake.revoked.count("delegated-1"), 1)

    @patch.dict("os.environ", {"PERMISSION_SIGNING_KEY": "test-control-plane-signing-key-123456"})
    @patch("control_plane.GitHubAppTokenBroker.from_environment")
    def test_initialize_failure_attempts_immediate_token_revocation(self, from_environment):
        fake = FakeGitHubBroker()
        fake.fail_repository_verification = True
        from_environment.return_value = fake
        plane = SupervisorControlPlane("owner/repo")
        with self.assertRaisesRegex(PermissionError, "did not confirm the exact repository-scoped supervisor token"):
            plane.initialize()
        self.assertIn("root-token", fake.revoked)
        self.assertIsNone(plane.supervisor_token)
        self.assertIn(
            "initialization_token_revoked_after_failure",
            [item["event"] for item in plane.audit_events],
        )

    @patch.dict("os.environ", {"PERMISSION_SIGNING_KEY": "test-control-plane-signing-key-123456"})
    @patch("control_plane.GitHubAppTokenBroker.from_environment")
    def test_initialize_revocation_failure_is_audited_and_retained_for_retry(self, from_environment):
        fake = FakeGitHubBroker()
        fake.fail_repository_verification = True
        fake.fail_revocations.add("root-token")
        from_environment.return_value = fake
        plane = SupervisorControlPlane("owner/repo")
        with self.assertRaisesRegex(PermissionError, "did not confirm the exact repository-scoped supervisor token"):
            plane.initialize()
        self.assertEqual(plane.supervisor_token, "root-token")
        self.assertIn(
            "initialization_token_revocation_failed",
            [item["event"] for item in plane.audit_events],
        )
        fake.fail_revocations.clear()
        self.assertEqual(plane.close(), [])
        self.assertIsNone(plane.supervisor_token)
        self.assertIn("root-token", fake.revoked)

    @patch.dict("os.environ", {"PERMISSION_SIGNING_KEY": "test-control-plane-signing-key-123456"})
    @patch("control_plane.GitHubAppTokenBroker.from_environment")
    def test_cleanup_emits_auditable_token_revocation_evidence(self, from_environment):
        fake = FakeGitHubBroker()
        from_environment.return_value = fake
        plane = SupervisorControlPlane("owner/repo")
        plane.initialize()
        grant = plane.delegate(
            task_id="TASK_AUDIT",
            agent_id="worker-audit",
            role="coder",
            capabilities={"repo.read"},
        )
        warnings = plane.close()
        self.assertEqual(warnings, [])
        events = [item["event"] for item in plane.audit_events]
        self.assertIn("delegated_token_revoked", events)
        self.assertIn("supervisor_token_revoked", events)
        self.assertEqual(len(plane._delegations), 0)
        self.assertIsNone(plane.supervisor_token)

    @patch.dict("os.environ", {"PERMISSION_SIGNING_KEY": "test-control-plane-signing-key-123456"})
    @patch("control_plane.GitHubAppTokenBroker.from_environment")
    def test_close_attempts_root_token_even_when_delegated_revocation_fails(self, from_environment):
        fake = FakeGitHubBroker()
        from_environment.return_value = fake
        plane = SupervisorControlPlane("owner/repo")
        plane.initialize()
        grant = plane.delegate(
            task_id="TASK_CLEANUP_2",
            agent_id="worker-two",
            role="reader",
            capabilities={"repo.read"},
        )
        fake.fail_revocations.add("delegated-1")
        warnings = plane.close()
        self.assertTrue(warnings)
        self.assertIn("root-token", fake.revoked)
        self.assertIsNone(plane.supervisor_token)
        self.assertIn(grant.grant_id, plane._delegations)


if __name__ == "__main__":
    unittest.main()
