"""Tests for supervisor-controlled delegated access lifecycle."""
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from control_plane import SupervisorControlPlane
from permissions import PermissionBroker


class FakeGitHubBroker:
    def __init__(self):
        self.minted = []
        self.revoked = []

    def mint_supervisor_token(self):
        return {
            "token": "root-token",
            "expires_at": "later",
            "permissions": {
                "administration": "write", "contents": "write",
                "pull_requests": "write", "actions": "write", "workflows": "write",
            },
        }

    def verify_repository_admin(self, token, repository):
        if token != "root-token":
            raise AssertionError("Unexpected supervisor token.")
        return {"repository": repository, "admin": True, "default_branch": "main"}

    def mint_for_capabilities(self, capabilities):
        token = "delegated-" + str(len(self.minted) + 1)
        self.minted.append((token, set(capabilities)))
        return {"token": token}

    def revoke_installation_token(self, token):
        self.revoked.append(token)


class ControlPlaneTests(unittest.TestCase):
    @patch.dict("os.environ", {"PERMISSION_SIGNING_KEY": "test-control-plane-signing-key-123456"})
    @patch("control_plane.GitHubAppTokenBroker.from_environment")
    def test_delegated_token_is_scoped_and_revoked(self, from_environment):
        fake = FakeGitHubBroker()
        from_environment.return_value = fake
        plane = SupervisorControlPlane("owner/repo")
        self.assertTrue(plane.initialize()["admin"])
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
        with self.assertRaises(PermissionError):
            plane.authorize(grant.grant_id, agent_id="different-model", capability="repo.write")
        plane.revoke(grant.grant_id)
        with self.assertRaises(PermissionError):
            plane.authorize(grant.grant_id, agent_id="model-coder", capability="repo.write")
        plane.close()
        self.assertIn("delegated-1", fake.revoked)
        self.assertIn("root-token", fake.revoked)


if __name__ == "__main__":
    unittest.main()
