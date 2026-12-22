import unittest

from supervisor import (\n    SupervisorError, execution_report_path, format_run_report,\n    parse_proposal, safe_path,\n)


class SupervisorSafetyTests(unittest.TestCase):
    def test_allows_normal_project_paths(self):
        self.assertEqual(safe_path("docs/PROJECT_CHARTER.md"), "docs/PROJECT_CHARTER.md")
        self.assertEqual(safe_path("src/learning/lesson.py"), "src/learning/lesson.py")

    def test_rejects_path_traversal(self):
        for path in ("../secret.txt", "docs/../../secret.txt", "/tmp/file.txt"):
            with self.subTest(path=path):
                with self.assertRaises(SupervisorError):
                    safe_path(path)

    def test_rejects_protected_locations(self):
        for path in (".github/workflows/x.yml", ".ai/SUPERVISOR_RULES.md",
                     "docs/reports/own-report.md", "src/.env", "keys/private.pem"):
            with self.subTest(path=path):
                with self.assertRaises(SupervisorError):
                    safe_path(path)

    def test_rejects_malformed_json(self):
        with self.assertRaises(SupervisorError):
            parse_proposal("not-json")

    def test_rejects_multiple_top_level_json_documents(self):
        first = '{"summary":"first","files":[{"path":"docs/a.md","content":"a"}]}'
        second = '{"summary":"second","files":[{"path":"docs/b.md","content":"b"}]}'
        with self.assertRaises(SupervisorError):
            parse_proposal(first + "\n" + second)

    def test_rejects_trailing_non_json_content(self):
        payload = '{"summary":"valid","files":[{"path":"docs/a.md","content":"a"}]}'
        with self.assertRaises(SupervisorError):
            parse_proposal(payload + "\nAdditional commentary")


    def test_rejects_duplicate_paths(self):
        payload = {
            "summary": "test",
            "files": [
                {"path": "docs/a.md", "content": "one"},
                {"path": "docs/a.md", "content": "two"},
            ],
        }
        with self.assertRaises(SupervisorError):
            parse_proposal(__import__("json").dumps(payload))

    def test_accepts_valid_proposal(self):
        payload = {
            "summary": "Add a documentation page",
            "files": [{"path": "docs/example.md", "content": "# Example\n"}],
        }
        result = parse_proposal(__import__("json").dumps(payload))
        self.assertEqual(result["files"][0]["path"], "docs/example.md")

    def test_accepts_valid_no_change_proposal(self):
        payload = {"summary": "No repository changes are required.", "files": []}
        result = parse_proposal(__import__("json").dumps(payload))
        self.assertEqual(result["files"], [])

    def test_rejects_credential_patterns(self):
        payload = {
            "summary": "bad",
            "files": [{"path": "docs/example.md", "content": "token ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"}],
        }
        with self.assertRaises(SupervisorError):
            parse_proposal(__import__("json").dumps(payload))


    def test_reads_only_allowlisted_supervisor_context(self):
        self.assertEqual(
            safe_path(".ai/SUPERVISOR_RULES.md", purpose="read"),
            ".ai/SUPERVISOR_RULES.md",
        )
        self.assertEqual(
            safe_path(".github/scripts/supervisor.py", purpose="read"),
            ".github/scripts/supervisor.py",
        )
        with self.assertRaises(SupervisorError):
            safe_path(".github/workflows/guard.yml", purpose="read")

    def test_writes_only_allowlisted_supervisor_maintenance_files(self):
        self.assertEqual(
            safe_path(".github/scripts/supervisor.py"),
            ".github/scripts/supervisor.py",
        )
        self.assertEqual(
            safe_path(".github/scripts/test_supervisor.py"),
            ".github/scripts/test_supervisor.py",
        )
        for path in (".ai/SUPERVISOR_RULES.md", ".github/workflows/gemini-supervisor.yml"):
            with self.subTest(path=path):
                with self.assertRaises(SupervisorError):
                    safe_path(path)

    def test_run_report_covers_no_change_and_failure_states(self):
        no_change = format_run_report(
            status="NO CHANGES PROPOSED",
            run_id="123",
            attempt="1",
            task="Review the supervisor",
            summary="No files need changes.",
        )
        self.assertIn("NO CHANGES PROPOSED", no_change)
        self.assertIn("No automatic merge was performed.", no_change)

        failure = format_run_report(
            status="FAILED — NO MERGE PERFORMED",
            run_id="123",
            attempt="2",
            task="Repair supervisor",
            error="Gemini API unavailable",
        )
        self.assertIn("FAILED — NO MERGE PERFORMED", failure)
        self.assertIn("Gemini API unavailable", failure)

    def test_task_id_uses_stable_execution_report_name(self):
        self.assertEqual(
            execution_report_path("Execute TASK_001: project charter", "123", "1"),
            "docs/reports/TASK_001_EXECUTION_REPORT.md",
        )

    def test_non_task_run_uses_unique_execution_report_name(self):
        self.assertEqual(
            execution_report_path("Run a general smoke test", "123", "2"),
            "docs/reports/AUTO_TASK_123_ATTEMPT_2_EXECUTION_REPORT.md",
        )


if __name__ == "__main__":
    unittest.main()
