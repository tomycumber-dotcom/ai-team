"""Tests for GitHub App environment-based credential loading."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from github_app import GitHubAppTokenBroker


class GitHubAppEnvironmentTests(unittest.TestCase):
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

    def test_reports_exact_missing_installation_permissions_before_minting(self):
        broker = GitHubAppTokenBroker(
            app_id="123456",
            private_key="-----BEGIN PRIVATE KEY-----\\nexample\\n-----END PRIVATE KEY-----",
            installation_id="987654",
        )
        broker.installed_permissions = lambda: {"metadata": "read", "contents": "write"}
        with self.assertRaisesRegex(
            Exception, "administration:write"
        ):
            broker.mint_installation_token({
                "metadata": "read",
                "contents": "write",
                "administration": "write",
            })

    @patch.dict(os.environ, {}, clear=True)
    def test_missing_required_secret_raises_clear_key_error(self):
        with self.assertRaises(KeyError):
            GitHubAppTokenBroker.from_environment()


if __name__ == "__main__":
    unittest.main()
