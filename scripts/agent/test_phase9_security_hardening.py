"""Offline adversarial regression tests for Phase 9 public security hardening."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import github_app
import github_tools
import run_agent
import supervisor_orchestrator as supervisor


ROOT = Path(__file__).resolve().parents[2]


class SensitiveFileGuardTests(unittest.TestCase):
    def test_guard_checks_rename_paths_without_rename_detection(self):
        source = (ROOT / ".github/workflows/guard.yml").read_text(encoding="utf-8")
        self.assertIn("git diff --no-renames --name-only", source)
        self.assertIn("lower_file=\"${file,,}\"", source)
        self.assertIn("Blocked sensitive path:", source)

    def test_guard_scans_txt_content_without_printing_matches(self):
        source = (ROOT / ".github/workflows/guard.yml").read_text(encoding="utf-8")
        self.assertIn("git show \"$HEAD_SHA:$file\" | python -c", source)
        self.assertIn("GitHub token", source)
        self.assertIn("PEM private key", source)
        self.assertIn("Blocked secret-like content:", source)
        self.assertNotIn("print(match.group", source)
        self.assertIn("placeholder", source)

    def test_guard_rejects_symlink_git_mode(self):
        source = (ROOT / ".github/workflows/guard.yml").read_text(encoding="utf-8")
        self.assertIn("120000", source)
        self.assertIn("Blocked symlink path:", source)


class GitHubAppBoundaryTests(unittest.TestCase):
    def test_supervisor_token_requests_only_minimal_root_permissions(self):
        broker = object.__new__(github_app.GitHubAppTokenBroker)
        expected = {"token": "scoped-token", "permissions": {"contents": "write", "metadata": "read"}}
        with mock.patch.object(broker, "mint_installation_token", return_value=expected) as mint:
            result = broker.mint_supervisor_token(repository_names=["ai-team"])
        mint.assert_called_once_with(
            {"contents": "write", "metadata": "read"},
            repository_ids=None,
            repository_names=["ai-team"],
        )
        self.assertIs(result, expected)

    def test_unknown_api_path_is_default_denied(self):
        broker = object.__new__(github_app.GitHubAppTokenBroker)
        broker._installation_tokens = {"installation-token"}
        broker.api_base = "https://api.github.com"
        with self.assertRaises(github_app.GitHubAppError):
            broker._request("GET", "/user", "installation-token")

    def test_installation_token_endpoint_accepts_only_installation_token(self):
        broker = object.__new__(github_app.GitHubAppTokenBroker)
        broker._installation_tokens = {"installation-token"}
        broker.api_base = "https://api.github.com"
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"{}"
        with mock.patch.object(github_app.urllib.request, "urlopen", return_value=response):
            self.assertEqual(broker._request("DELETE", "/installation/token", "installation-token"), {})
        with self.assertRaises(github_app.GitHubAppError):
            broker._request("DELETE", "/installation/token", "header.payload.signature")


class SubprocessEnvironmentTests(unittest.TestCase):
    def test_unusual_parent_credentials_do_not_reach_git_subprocess(self):
        env = {
            "PATH": "/usr/bin", "HOME": "/tmp/home", "LANG": "C.UTF-8",
            "CUSTOM_AUTH_CRED": "must-not-propagate",
            "DATABASE_URL": "must-not-propagate",
            "GITHUB_TOKEN": "must-not-propagate",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(
                run_agent.subprocess, "run",
                return_value=SimpleNamespace(returncode=0, stdout="clean"),
            ) as called:
                self.assertEqual(run_agent.git_output("status"), "clean")
        child_env = called.call_args.kwargs["env"]
        self.assertEqual(child_env["PATH"], "/usr/bin")
        self.assertNotIn("CUSTOM_AUTH_CRED", child_env)
        self.assertNotIn("DATABASE_URL", child_env)
        self.assertNotIn("GITHUB_TOKEN", child_env)


class SmartResumeTests(unittest.TestCase):
    def _payload(self, *, sha="a" * 40, duplicate=False):
        row = {
            "subtask_id": "worker-1", "title": "Worker", "layer": "worker_team",
            "assigned_route": "route-a", "provider": "provider-a", "state": "COMPLETED",
            "files_changed": ["src/result.txt"], "summary": "completed",
            "blocker_or_error": "", "fallback_history": [], "tokens_used": 12,
            "file_shas": {"src/result.txt": sha},
        }
        rows = [row, dict(row)] if duplicate else [row]
        return json.dumps({
            "overall_status": "COMPLETED", "target_repo": "owner/repo",
            "branch": "task/one", "task_fingerprint": "fingerprint",
            "base_sha": "b" * 40, "subtasks": rows,
        })

    def _parse(self, raw):
        return supervisor.parse_resume_status_json(
            raw, target_repo="owner/repo",
            task_fingerprint="fingerprint", base_sha="b" * 40,
        )

    def test_rejects_file_sha_mismatch(self):
        with mock.patch.object(supervisor, "_current_blob_sha", return_value="c" * 40):
            resumed, ids, message = self._parse(self._payload())
        self.assertEqual(resumed, [])
        self.assertEqual(ids, set())
        self.assertIn("ignored", message)

    def test_rejects_duplicate_subtask_ids(self):
        with mock.patch.object(supervisor, "_current_blob_sha", return_value="a" * 40):
            resumed, ids, message = self._parse(self._payload(duplicate=True))
        self.assertEqual(resumed, [])
        self.assertEqual(ids, set())
        self.assertIn("ignored", message)

    def test_accepts_only_matching_file_sha(self):
        with mock.patch.object(supervisor, "_current_blob_sha", return_value="a" * 40):
            resumed, ids, message = self._parse(self._payload())
        self.assertEqual(ids, {"worker-1"})
        self.assertEqual(len(resumed), 1)
        self.assertIn("verified", message)


class ModelPathBoundaryTests(unittest.TestCase):
    def test_workflow_and_engine_paths_are_not_model_readable(self):
        for path in (
            ".github/workflows/guard.yml",
            ".github/workflows/supervisor-validation.yml",
            ".ai-team-engine/scripts/agent/config.py",
        ):
            with self.subTest(path=path):
                with self.assertRaises(PermissionError):
                    github_tools.safe_repo_path(path)


class PublicOutputSanitizerTests(unittest.TestCase):
    def test_redacts_tokens_private_urls_and_emails(self):
        source = (
            "token=ghp_abcdefghijklmnopqrstuvwxyz123456 "  # TEST_FIXTURE: dummy token pattern only
            "contact=person@example.com "
            "url=http://127.0.0.1:8080/internal "
            "key=AIza0123456789abcdefghijklmnopqrstuvwxyzABCDE"  # TEST_FIXTURE: dummy API-key pattern only
        )
        result = supervisor.sanitize_public_text(source)
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz123456", result)
        self.assertNotIn("person@example.com", result)
        self.assertNotIn("127.0.0.1:8080", result)
        self.assertNotIn("AIza0123456789abcdefghijklmnopqrstuvwxyzABCDE", result)
        self.assertIn("[REDACTED", result)

    def test_public_reports_withhold_raw_prompt(self):
        result = supervisor.sanitize_public_report(supervisor.build_success_report("owner/repo", "task/branch", "private raw prompt", "done"), "private raw prompt")
        self.assertNotIn("private raw prompt", result)
        self.assertIn("Task text withheld", result)


if __name__ == "__main__":
    unittest.main()
