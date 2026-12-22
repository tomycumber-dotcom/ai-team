"""Tests for safe task-mode behavior in the multi-model agent."""
import os
import tempfile
import unittest
from unittest.mock import patch

import run_agent


class AgentTaskModeTests(unittest.TestCase):
    def test_inspection_and_proposal_tasks_are_read_only(self):
        for task_type in ("inspection_and_documentation_proposal", "read_only_audit", "readonly"):
            with self.subTest(task_type=task_type):
                self.assertTrue(run_agent.plan_is_read_only(
                    __import__("json").dumps({"task_type": task_type})
                ))

    def test_implementation_tasks_remain_mutating(self):
        self.assertFalse(run_agent.plan_is_read_only(
            '{"task_type":"feature_implementation"}'
        ))

    def test_invalid_plan_is_not_silently_read_only(self):
        self.assertFalse(run_agent.plan_is_read_only("not-json"))

    def test_read_only_mode_blocks_write_tool_dispatch(self):
        previous = run_agent.READ_ONLY_TASK
        try:
            run_agent.READ_ONLY_TASK = True
            result = run_agent.dispatch_tool(
                "write_file",
                {"path": "src/should-not-exist.txt", "content": "blocked"},
            )
            self.assertIn("disabled", result.get("error", "").lower())
        finally:
            run_agent.READ_ONLY_TASK = previous

    def test_read_only_completion_sets_workflow_skip_flag(self):
        with tempfile.NamedTemporaryFile(mode="r+", encoding="utf-8") as env_file:
            with patch.dict(os.environ, {"GITHUB_ENV": env_file.name}):
                run_agent.mark_read_only_completion()
            env_file.seek(0)
            self.assertEqual(env_file.read(), "SUPERVISOR_NO_CHANGES=true\n")

    def test_repository_guidance_files_are_readable(self):
        self.assertEqual(run_agent.resolve_read_path("AGENTS.md").name, "AGENTS.md")
        self.assertEqual(run_agent.resolve_read_path("README.md").name, "README.md")

    def test_sensitive_files_remain_blocked(self):
        with self.assertRaises(ValueError):
            run_agent.resolve_read_path(".env")


if __name__ == "__main__":
    unittest.main()
