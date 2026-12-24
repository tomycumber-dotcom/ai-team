"""Tests for GitHub App environment-based credential loading."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from github_app import CAPABILITY_TO_APP_PERMISSION, LOCAL_ONLY_CAPABILITIES, GitHubAppTokenBroker


class GitHubAppEnvironmentTests(unittest.TestCase):
    def test_checks_run_is_local_only_and_has_no_app_permission_mapping(self):
        self.assertIn("checks.run", LOCAL_ONLY_CAPABILITIES)
        self.assertNotIn("checks.run", CAPABILITY_TO_APP_PERMISSION)

    @patch.dict(
        os.environ,
        {
            "SUPERVISOR_APP_ID": "123456",
            "SUPERVISOR_APP_PRIVATE_KEY": "-----BEGIN PRIVATE KEY-----\\nexample\\n-----END PRIVATE KEY-----",
            "SUPERVISOR_APP_INSTALLATION_ID": "987654",
        },
        clear=True,
    )
    def test_loads_credentials_from_supported_secret_names(self):
        broker = GitHubAppTokenBroker.from_environment()
        self.assertEqual(broker.app_id, "123456")
        self.assertEqual(broker.installation_id, "987654")
        self.assertIn("BEGIN PRIVATE KEY", broker.private_key)
        self.assertIn("\n", broker.private_key)

    @patch.dict(os.environ, {}, clear=True)
    def test_missing_required_secret_raises_clear_key_error(self):
        with self.assertRaises(KeyError):
            GitHubAppTokenBroker.from_environment()

    @patch.dict(
        os.environ,
        {
            "SUPERVISOR_APP_ID": "123456",
            "SUPERVISOR_APP_PRIVATE_KEY": "-----BEGIN PRIVATE KEY-----\\nexample\\n-----END PRIVATE KEY-----",
            "SUPERVISOR_APP_INSTALLATION_ID": "987654",
        },
        clear=True,
    )
    def test_repository_access_check_does_not_claim_user_admin_role(self):
        broker = GitHubAppTokenBroker.from_environment()
        with patch.object(broker, "_request", return_value={
            "full_name": "owner/repo",
            "default_branch": "main",
            "visibility": "private",
        }) as request:
            result = broker.verify_repository_access("installation-token", "owner/repo")
        self.assertTrue(result["access_verified"])
        self.assertNotIn("admin", result)
        self.assertEqual(result["default_branch"], "main")
        request.assert_called_once_with("GET", "/repos/owner/repo", "installation-token")


    def test_failed_scope_mismatch_revocation_is_retained_and_retried(self):
        broker = GitHubAppTokenBroker(
            app_id="123456",
            private_key="-----BEGIN PRIVATE KEY-----\\nexample\\n-----END PRIVATE KEY-----",
            installation_id="987654",
        )
        with (
            patch.object(broker, "installed_permissions", return_value={"contents": "write", "metadata": "read"}),
            patch.object(broker, "_app_jwt", return_value="app-jwt"),
            patch.object(broker, "_request", side_effect=[
                {"token": "temporary-token", "permissions": {"contents": "write", "metadata": "read", "actions": "write"}},
                RuntimeError("temporary revoke outage"),
            ]),
        ):
            with self.assertRaisesRegex(Exception, "unexpected permission scope"):
                broker.mint_installation_token({"contents": "read", "metadata": "read"})
        self.assertIn("temporary-token", broker._pending_revocations)
        with patch.object(broker, "_request", return_value={}):
            self.assertEqual(broker.retry_pending_revocations(), [])
        self.assertNotIn("temporary-token", broker._pending_revocations)

if __name__ == "__main__":
    unittest.main()
