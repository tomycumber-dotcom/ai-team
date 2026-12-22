import unittest

from supervisor import SupervisorError, execution_report_path, parse_proposal, safe_path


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
