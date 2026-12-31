"""Safety and capability-filtering tests for delegated GitHub operations."""
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from github_tools import GitHubOperationBroker, TOOL_CAPABILITIES, TOOL_DECLARATIONS, TOOL_REQUIRED_CAPABILITIES, openai_tool_declarations, safe_repo_path
from permissions import SUPERVISOR_CAPABILITIES


class GitHubToolSafetyTests(unittest.TestCase):
    def test_every_declared_tool_has_a_known_capability_contract(self):
        declared = {item["name"] for item in TOOL_DECLARATIONS}
        self.assertEqual(declared, set(TOOL_CAPABILITIES))
        self.assertTrue(set(TOOL_REQUIRED_CAPABILITIES).issubset(declared))
        self.assertTrue(set(TOOL_CAPABILITIES.values()).issubset(SUPERVISOR_CAPABILITIES))
        for required in TOOL_REQUIRED_CAPABILITIES.values():
            self.assertTrue(required.issubset(SUPERVISOR_CAPABILITIES))

    def test_safe_paths_accept_repository_relative_source(self):
        self.assertEqual(safe_repo_path("src/app/main.ts"), "src/app/main.ts")

    def test_safe_paths_reject_traversal_and_absolute_paths(self):
        for value in ("../secrets.txt", "/etc/passwd", "src/../../secret", "src//file.ts"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                safe_repo_path(value)

    def test_safe_paths_reject_secret_and_generated_paths(self):
        for value in (".env", ".env.production", "keys/app.pem", "node_modules/pkg/a.js", ".git/config"):
            with self.subTest(value=value), self.assertRaises(PermissionError):
                safe_repo_path(value)

    def test_delegated_catalogue_contains_only_granted_capabilities(self):
        tools = openai_tool_declarations({"repo.read", "pull_request.read"})
        names = {item["function"]["name"] for item in tools}
        self.assertIn("read_repository_file", names)
        self.assertIn("list_pull_requests", names)
        self.assertNotIn("write_repository_file", names)
        self.assertNotIn("create_task_branch", names)
        branch_tools = openai_tool_declarations({"repo.read", "branch.create"})
        self.assertIn("create_task_branch", {item["function"]["name"] for item in branch_tools})
        self.assertNotIn("update_repository_settings", names)
        self.assertNotIn("update_branch_protection", names)

    def test_zero_capability_specialist_gets_no_github_tools(self):
        broker = GitHubOperationBroker(
            repository="owner/repo",
            token="metadata-only-token",
            granted_capabilities=set(),
            allowed_branch="supervisor/test",
        )
        self.assertEqual(openai_tool_declarations(set()), [])
        with self.assertRaises(PermissionError):
            broker.execute("repository_overview", {})

    def test_delegated_broker_rejects_ungranted_operation(self):
        broker = GitHubOperationBroker(
            repository="owner/repo",
            token="scoped-token",
            granted_capabilities={"repo.read"},
            allowed_branch="supervisor/test",
        )
        with self.assertRaises(PermissionError):
            broker.execute("write_repository_file", {
                "path": "src/a.py", "branch": "task/x", "content": "x", "message": "x"
            })

    def test_delegated_file_write_is_bound_to_assigned_task_branch(self):
        broker = GitHubOperationBroker(
            repository="owner/repo",
            token="scoped-token",
            granted_capabilities={"repo.write", "repo.read"},
            allowed_branch="supervisor/test",
        )
        with self.assertRaisesRegex(PermissionError, "assigned task branch"):
            broker.execute("write_repository_file", {
                "path": "src/a.py", "branch": "other/branch", "content": "x", "message": "x"
            })

    def test_ruleset_listing_reports_plan_restriction_as_unavailable(self):
        broker = GitHubOperationBroker(
            repository="owner/repo",
            token="scoped-token",
            granted_capabilities={"repository.settings.read"},
            allowed_branch="supervisor/test",
        )
        with patch.object(
            broker,
            "_call",
            side_effect=RuntimeError(
                'GitHub API returned HTTP 403: {"message":"Upgrade to GitHub Pro '
                'or make this repository public to enable this feature.",'
                '"documentation_url":"https://docs.github.com/rest/repos/rules#get-all-repository-rulesets"}'
            ),
        ):
            result = broker.execute("list_repository_rulesets", {})
        self.assertEqual(result["availability"], "unavailable")
        self.assertEqual(result["verification"], "NOT VERIFIED")
        self.assertEqual(result["reason"], "github_plan_restriction")
        self.assertEqual(result["rulesets"], [])

    def test_single_ruleset_read_reports_plan_restriction_as_unavailable(self):
        broker = GitHubOperationBroker(
            repository="owner/repo",
            token="scoped-token",
            granted_capabilities={"repository.settings.read"},
            allowed_branch="supervisor/test",
        )
        with patch.object(
            broker,
            "_call",
            side_effect=RuntimeError(
                "HTTP 403: Upgrade to GitHub Pro to enable repository rulesets."
            ),
        ):
            result = broker.execute("read_repository_ruleset", {"ruleset_id": 123})
        self.assertEqual(result["availability"], "unavailable")
        self.assertEqual(result["verification"], "NOT VERIFIED")
        self.assertEqual(result["ruleset_id"], 123)

    def test_ruleset_permission_denial_is_not_silently_downgraded(self):
        broker = GitHubOperationBroker(
            repository="owner/repo",
            token="scoped-token",
            granted_capabilities={"repository.settings.read"},
            allowed_branch="supervisor/test",
        )
        with patch.object(
            broker,
            "_call",
            side_effect=RuntimeError("GitHub API returned HTTP 403: Resource not accessible by integration"),
        ):
            with self.assertRaisesRegex(RuntimeError, "Resource not accessible by integration"):
                broker.execute("list_repository_rulesets", {})

    def test_ruleset_not_found_is_not_misclassified_as_plan_restriction(self):
        broker = GitHubOperationBroker(
            repository="owner/repo",
            token="scoped-token",
            granted_capabilities={"repository.settings.read"},
            allowed_branch="supervisor/test",
        )
        with patch.object(
            broker,
            "_call",
            side_effect=RuntimeError("GitHub API returned HTTP 404: Not Found"),
        ):
            with self.assertRaisesRegex(RuntimeError, "HTTP 404"):
                broker.execute("list_repository_rulesets", {})

    def test_repository_owner_cannot_be_removed_as_collaborator(self):
        broker = GitHubOperationBroker(
            repository="owner/repo",
            token="scoped-token",
            granted_capabilities={"collaborators.manage"},
            allowed_branch="supervisor/test",
        )
        with self.assertRaises(PermissionError):
            broker.execute("remove_collaborator", {"username": "owner"})

    def test_delegated_broker_rejects_direct_main_write(self):
        broker = GitHubOperationBroker(
            repository="owner/repo",
            token="scoped-token",
            granted_capabilities={"repo.write", "repo.read"},
            allowed_branch="supervisor/test",
        )
        with self.assertRaises(PermissionError):
            broker.execute("write_repository_file", {
                "path": "src/a.py", "branch": "main", "content": "x", "message": "x"
            })


if __name__ == "__main__":
    unittest.main()


class Run92RemoteWriteSanitizationTests(unittest.TestCase):
    def test_safe_repo_path_rejects_corrupted_model_values(self):
        for value in (
            "src/\\nfile.json",
            "src/\nfile.json",
            "src/file.json\\r",
            "src/file.json\r",
            '"src/file.json"',
            "'src/file.json",
            'src/file.json"',
            r"..\\outside.json",
            "src/<value#9da5e186>/file.json",
            "src/\x02file.json",
            "../outside.json",
        ):
            with self.subTest(path=value), self.assertRaises(ValueError):
                safe_repo_path(value)

    def test_remote_json_write_is_rejected_before_any_github_call(self):
        broker = GitHubOperationBroker(
            repository="owner/repo",
            token="scoped-token",
            granted_capabilities={"repo.write", "repo.read"},
            allowed_branch="supervisor/test",
        )
        with patch.object(broker, "_call") as api_call:
            with self.assertRaisesRegex(ValueError, "Invalid JSON"):
                broker.execute("write_repository_file", {
                    "path": "packages/contracts/example.json",
                    "branch": "supervisor/test",
                    "content": "<value#9da5e186>\\n{\\\"ok\\\":true}",
                    "message": "test",
                })
            api_call.assert_not_called()
