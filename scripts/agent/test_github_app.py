"""Tests for GitHub App environment-based credential loading."""
from __future__ import annotations

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from github_app import CAPABILITY_TO_APP_PERMISSION, LOCAL_ONLY_CAPABILITIES, GitHubAppError, GitHubAppTokenBroker
from github_tools import GitHubOperationBroker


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
        with self.assertRaisesRegex(Exception, "SUPERVISOR_APP_ID.*SUPERVISOR_APP_INSTALLATION_ID.*SUPERVISOR_APP_PRIVATE_KEY"):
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


    def test_app_jwt_is_rejected_for_repository_metadata_endpoint(self):
        broker = GitHubAppTokenBroker(
            app_id="123456",
            private_key="-----BEGIN PRIVATE KEY-----\\nexample\\n-----END PRIVATE KEY-----",
            installation_id="987654",
        )
        with patch.object(broker, "_app_jwt", return_value="header.payload.signature"):
            with self.assertRaisesRegex(Exception, "App JWTs cannot authenticate"):
                broker.repository_id("owner/repo", broker._app_jwt())

    def test_installation_token_request_is_scoped_to_exactly_one_repository_name(self):
        broker = GitHubAppTokenBroker(
            app_id="123456",
            private_key="-----BEGIN PRIVATE KEY-----\\nexample\\n-----END PRIVATE KEY-----",
            installation_id="987654",
        )
        with patch.object(broker, "installed_permissions", return_value={"contents": "write", "metadata": "read"}), \
             patch.object(broker, "_app_jwt", return_value="app-jwt"), \
             patch.object(broker, "_request", side_effect=[
                 {"token": "installation-token", "permissions": {"contents": "write", "metadata": "read"},
                  "repositories": [{"id": 42, "name": "repo", "full_name": "owner/repo"}]},
             ]) as request:
            issued = broker.mint_installation_token(
                {"contents": "write", "metadata": "read"}, repository_names=["repo"]
            )
        self.assertEqual(issued["token"], "installation-token")
        mint_call = request.call_args_list[0]
        self.assertEqual(mint_call.args[0], "POST")
        self.assertEqual(mint_call.args[1], "/app/installations/987654/access_tokens")
        self.assertEqual(mint_call.args[3]["repositories"], ["repo"])
        self.assertNotIn("repository_ids", mint_call.args[3])

    def test_unrestricted_or_multi_repository_token_requests_are_rejected(self):
        broker = GitHubAppTokenBroker(
            app_id="123456",
            private_key="-----BEGIN PRIVATE KEY-----\\nexample\\n-----END PRIVATE KEY-----",
            installation_id="987654",
        )
        with self.assertRaisesRegex(ValueError, "Exactly one repository restriction"):
            broker.mint_installation_token({"contents": "read"})
        with self.assertRaisesRegex(ValueError, "exactly one repository"):
            broker.mint_installation_token({"contents": "read"}, repository_ids=[1, 2])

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
                {"token": "temporary-token", "permissions": {"contents": "write", "metadata": "read", "actions": "write"}, "repositories": [{"id": 1, "name": "repo"}]},
                RuntimeError("temporary revoke outage"),
            ]),
        ):
            with self.assertRaisesRegex(Exception, "unexpected permission scope"):
                broker.mint_installation_token({"contents": "read", "metadata": "read"}, repository_ids=[1])
        self.assertIn("temporary-token", broker._pending_revocations)
        with patch.object(broker, "_request", return_value={}):
            self.assertEqual(broker.retry_pending_revocations(), [])
        self.assertNotIn("temporary-token", broker._pending_revocations)


    def test_github_app_endpoints_accept_app_jwt_for_installation_token_minting(self):
        broker = GitHubAppTokenBroker(
            app_id="123456",
            private_key="-----BEGIN PRIVATE KEY-----\\nexample\\n-----END PRIVATE KEY-----",
            installation_id="987654",
        )
        app_jwt = "header.payload.signature"
        installation_token = "ghs_repository_scoped_token"
        seen = []

        class FakeResponse:
            def __init__(self, payload):
                self.payload = json.dumps(payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return self.payload

        def fake_urlopen(request, timeout):
            path = request.full_url.removeprefix(broker.api_base)
            authorization = request.get_header("Authorization")
            seen.append((request.get_method(), path, authorization, request.data))
            if path == "/app/installations/987654":
                return FakeResponse({"permissions": {"contents": "write", "metadata": "read"}})
            if path == "/app/installations/987654/access_tokens":
                return FakeResponse({
                    "token": installation_token,
                    "permissions": {"contents": "write", "metadata": "read"},
                    "repositories": [{"id": 42, "name": "repo", "full_name": "owner/repo"}],
                })
            if path.startswith("/repos/") and authorization == f"Bearer {app_jwt}":
                raise AssertionError("GitHub App JWT must never be sent to a /repos endpoint")
            raise AssertionError(f"Unexpected mocked GitHub request: {path}")

        with (
            patch.object(broker, "_app_jwt", return_value=app_jwt),
            patch("github_app.urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            issued = broker.mint_installation_token(
                {"contents": "write", "metadata": "read"},
                repository_names=["repo"],
            )

        self.assertEqual(issued["token"], installation_token)
        self.assertEqual([item[1] for item in seen], [
            "/app/installations/987654",
            "/app/installations/987654/access_tokens",
        ])
        self.assertTrue(all(item[2] == f"Bearer {app_jwt}" for item in seen))
        self.assertEqual(json.loads(seen[1][3].decode("utf-8"))["repositories"], ["repo"])

        # The same App JWT is rejected before an HTTP request can reach /repos.
        with (
            patch.object(broker, "_app_jwt", return_value=app_jwt),
            patch("github_app.urllib.request.urlopen") as urlopen,
        ):
            with self.assertRaisesRegex(GitHubAppError, "App JWTs cannot authenticate"):
                broker.request_with_token(app_jwt, "GET", "/repos/owner/repo")
            urlopen.assert_not_called()

    def test_repository_metadata_reads_require_installation_token_only(self):
        broker = GitHubAppTokenBroker(
            app_id="123456",
            private_key="-----BEGIN PRIVATE KEY-----\\nexample\\n-----END PRIVATE KEY-----",
            installation_id="987654",
        )
        installation_token = "ghs_repository_scoped_token"
        seen = []

        class FakeResponse:
            def __init__(self, payload):
                self.payload = json.dumps(payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return self.payload

        def fake_urlopen(request, timeout):
            path = request.full_url.removeprefix(broker.api_base)
            authorization = request.get_header("Authorization")
            seen.append((request.get_method(), path, authorization))
            if authorization.startswith("Bearer header.payload."):
                raise AssertionError("App JWT must never authenticate /repos requests")
            return FakeResponse({
                "id": 42,
                "full_name": "owner/repo",
                "default_branch": "main",
                "visibility": "private",
            })

        with patch("github_app.urllib.request.urlopen", side_effect=fake_urlopen):
            self.assertEqual(broker.repository_id("owner/repo", installation_token), 42)
            access = broker.verify_repository_access(installation_token, "owner/repo")

        self.assertTrue(access["access_verified"])
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(path.startswith("/repos/") for _, path, _ in seen))
        self.assertTrue(all(auth == f"Bearer {installation_token}" for _, _, auth in seen))

        with patch("github_app.urllib.request.urlopen") as urlopen:
            with self.assertRaisesRegex(GitHubAppError, "App JWTs cannot authenticate"):
                broker.repository_id("owner/repo", "header.payload.signature")
            urlopen.assert_not_called()

    def test_supervisor_list_repository_files_accepts_git_issued_dotted_installation_token(self):
        broker = GitHubAppTokenBroker(
            app_id="123456",
            private_key="-----BEGIN PRIVATE KEY-----\\nexample\\n-----END PRIVATE KEY-----",
            installation_id="987654",
        )
        app_jwt = "header.payload.signature"
        # The mocked GitHub token deliberately has two dots: shape alone must
        # not override the fact that it was returned by the installation API.
        installation_token = "ghs_installation.part.two"
        seen = []

        class FakeResponse:
            def __init__(self, payload):
                self.payload = json.dumps(payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return self.payload

        def fake_urlopen(request, timeout):
            path = request.full_url.removeprefix(broker.api_base)
            authorization = request.get_header("Authorization")
            seen.append((request.get_method(), path, authorization))
            if path.startswith("/app/"):
                if authorization != f"Bearer {app_jwt}":
                    raise AssertionError("Only the App JWT may authenticate /app endpoints")
                if path == "/app/installations/987654":
                    return FakeResponse({"permissions": {"contents": "write", "metadata": "read"}})
                if path == "/app/installations/987654/access_tokens":
                    return FakeResponse({
                        "token": installation_token,
                        "permissions": {"contents": "write", "metadata": "read"},
                        "repositories": [{"id": 42, "name": "repo", "full_name": "owner/repo"}],
                    })
            if path.startswith("/repos/"):
                if authorization != f"Bearer {installation_token}":
                    raise AssertionError("Only the repository-scoped Installation Token may authenticate /repos endpoints")
                if path == "/repos/owner/repo/git/ref/heads/main":
                    return FakeResponse({"object": {"sha": "commit-sha"}})
                if path == "/repos/owner/repo/git/commits/commit-sha":
                    return FakeResponse({"tree": {"sha": "tree-sha"}})
                if path == "/repos/owner/repo/git/trees/tree-sha?recursive=1":
                    return FakeResponse({"tree": [], "truncated": False})
            raise AssertionError(f"Unexpected mocked GitHub request: {request.get_method()} {path}")

        with (
            patch.object(broker, "_app_jwt", return_value=app_jwt),
            patch("github_app.urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            issued = broker.mint_supervisor_token(repository_names=["repo"])
            control_plane = SimpleNamespace(
                repository="owner/repo",
                supervisor_token=issued["token"],
                github=broker,
            )
            github = GitHubOperationBroker(control_plane=control_plane)
            result = github.execute("list_repository_files", {"ref": "main"})

        self.assertEqual(result["files"], [])
        ref_request = next(item for item in seen if item[1] == "/repos/owner/repo/git/ref/heads/main")
        self.assertEqual(ref_request[2], f"Bearer {installation_token}")
        self.assertTrue(all(
            auth == f"Bearer {app_jwt}" for _, path, auth in seen if path.startswith("/app/")
        ))
        self.assertTrue(all(
            auth == f"Bearer {installation_token}" for _, path, auth in seen if path.startswith("/repos/")
        ))

        # Both directions are enforced at the HTTP boundary before transport.
        with patch("github_app.urllib.request.urlopen") as urlopen:
            with self.assertRaisesRegex(GitHubAppError, "App JWTs cannot authenticate"):
                broker.request_with_token(app_jwt, "GET", "/repos/owner/repo/git/ref/heads/main")
            urlopen.assert_not_called()
        with patch("github_app.urllib.request.urlopen") as urlopen:
            with self.assertRaisesRegex(GitHubAppError, "GitHub App JWT"):
                broker.request_with_token(installation_token, "GET", "/app/installations/987654")
            urlopen.assert_not_called()

if __name__ == "__main__":
    unittest.main()
