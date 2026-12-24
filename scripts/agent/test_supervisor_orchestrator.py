"""Tests that Gemini Helium remains the sole central supervisor."""
from __future__ import annotations

import json
import os
import unittest
from unittest.mock import Mock, patch

import supervisor_orchestrator as orchestrator
from google.genai import types
from github_tools import TOOL_DECLARATIONS


class SupervisorAuthorityTests(unittest.TestCase):
    def test_gemini_control_loop_retries_transient_429_without_model_fallback(self):
        class QuotaError(Exception):
            code = 429
        response = object()
        client = type("Client", (), {
            "models": type("Models", (), {
                "generate_content": Mock(side_effect=[QuotaError("RESOURCE_EXHAUSTED"), response])
            })()
        })()
        with patch.object(orchestrator.time, "sleep") as sleep:
            result = orchestrator.generate_gemini_with_retries(
                client, model="gemini-helium", contents=[], config={}, stage="test"
            )
        self.assertIs(result, response)
        self.assertEqual(client.models.generate_content.call_count, 2)
        sleep.assert_called_once_with(5)

    def test_gemini_control_loop_does_not_retry_fatal_authentication_errors(self):
        class AuthError(Exception):
            code = 401
        client = type("Client", (), {
            "models": type("Models", (), {
                "generate_content": Mock(side_effect=AuthError("invalid credential"))
            })()
        })()
        with patch.object(orchestrator.time, "sleep") as sleep:
            with self.assertRaisesRegex(AuthError, "invalid credential"):
                orchestrator.generate_gemini_with_retries(
                    client, model="gemini-helium", contents=[], config={}, stage="test"
                )
        sleep.assert_not_called()

    def test_plan_requires_exactly_the_seven_contract_keys(self):
        payload = {
            "objective": "Improve supervisor safety",
            "task_type": "implementation",
            "implementation_plan": ["Add strict validation"],
            "acceptance_criteria": ["Tests pass"],
            "likely_files": ["scripts/agent/config.py"],
            "delegation": ["coder"],
            "risks_and_gates": ["No direct main writes"],
        }
        self.assertIn("objective", orchestrator.validate_plan(json.dumps(payload), "Gemini Helium"))
        payload["unapproved_extra"] = "must be rejected"
        with self.assertRaisesRegex(RuntimeError, "exactly the seven required keys"):
            orchestrator.validate_plan(json.dumps(payload), "Gemini Helium")

    def test_gemini_retry_window_allows_provider_capacity_recovery(self):
        self.assertEqual(orchestrator.GEMINI_RETRY_DELAYS, (5, 15, 30))

    def test_specialist_environment_excludes_supervisor_and_provider_credentials(self):
        parent = {
            "GEMINI_API_KEY": "gemini-secret",
            "NVIDIA_API_KEY": "nvidia-secret",
            "MODEL_PROVIDER_KEYS_JSON": "{secret-map}",
            "SUPERVISOR_APP_ID": "app-id",
            "SUPERVISOR_APP_PRIVATE_KEY": "private-key",
            "SUPERVISOR_APP_INSTALLATION_ID": "installation-id",
            "GITHUB_APP_PRIVATE_KEY": "legacy-private-key",
            "PERMISSION_SIGNING_KEY": "signing-key",
            "GITHUB_TOKEN": "root-token",
            "GH_TOKEN": "root-gh-token",
            "ACTIONS_RUNTIME_TOKEN": "runtime-token",
            "DELEGATED_GITHUB_TOKEN": "stale-delegated-token",
            "TASK_GRANT_JSON": "stale-grant",
            "GITHUB_REPOSITORY": "owner/repo",
            "SUPERVISOR_BRANCH": "task-branch",
            "SAFE_SETTING": "kept",
        }
        child = orchestrator.specialist_environment(parent)
        for name in (
            "GEMINI_API_KEY", "NVIDIA_API_KEY", "MODEL_PROVIDER_KEYS_JSON",
            "SUPERVISOR_APP_ID", "SUPERVISOR_APP_PRIVATE_KEY",
            "SUPERVISOR_APP_INSTALLATION_ID", "GITHUB_APP_PRIVATE_KEY",
            "PERMISSION_SIGNING_KEY", "GITHUB_TOKEN", "GH_TOKEN",
            "ACTIONS_RUNTIME_TOKEN", "DELEGATED_GITHUB_TOKEN", "TASK_GRANT_JSON",
        ):
            self.assertNotIn(name, child)
        self.assertEqual(child["GITHUB_REPOSITORY"], "owner/repo")
        self.assertEqual(child["SUPERVISOR_BRANCH"], "task-branch")
        self.assertEqual(child["SAFE_SETTING"], "kept")

    def test_task_branch_creation_reuses_only_confirmed_duplicate_ref(self):
        class FakeGitHub:
            def __init__(self, error):
                self.error = error
                self.calls = []

            def execute(self, name, arguments):
                self.calls.append((name, arguments))
                if self.error:
                    raise RuntimeError(self.error)
                return {"branch": arguments["branch"], "sha": "abc123"}

        previous = list(orchestrator.ORCHESTRATION_AUDIT)
        orchestrator.ORCHESTRATION_AUDIT.clear()
        try:
            created = FakeGitHub(None)
            result = orchestrator.create_or_reuse_task_branch(created, "supervisor/test")
            self.assertEqual(result["sha"], "abc123")
            self.assertEqual(orchestrator.ORCHESTRATION_AUDIT[-1]["event"], "task_branch_created")

            duplicate = FakeGitHub("GitHub API returned HTTP 422: Reference already exists")
            result = orchestrator.create_or_reuse_task_branch(duplicate, "supervisor/test")
            self.assertEqual(result["status"], "reused")
            self.assertEqual(orchestrator.ORCHESTRATION_AUDIT[-1]["event"], "task_branch_reused")

            invalid = FakeGitHub("GitHub API returned HTTP 422: Invalid ref name")
            with self.assertRaisesRegex(RuntimeError, "Invalid ref name"):
                orchestrator.create_or_reuse_task_branch(invalid, "bad ref")
        finally:
            orchestrator.ORCHESTRATION_AUDIT[:] = previous

    def test_initial_repository_context_does_not_call_optional_settings_or_ruleset_endpoints(self):
        class FakeGitHub:
            def __init__(self):
                self.calls = []

            def execute(self, name, arguments):
                self.calls.append((name, arguments))
                if name == "repository_overview":
                    return {"full_name": "owner/repo"}
                if name == "list_repository_files":
                    return {"files": ["AGENTS.md", "README.md"]}
                if name == "read_repository_file":
                    return {"content": "policy"}
                raise AssertionError(f"Unexpected startup operation: {name}")

        github = FakeGitHub()
        context = orchestrator.load_initial_repository_context(github)
        self.assertEqual(context["overview"]["full_name"], "owner/repo")
        self.assertIn("AGENTS.md", context["guidance_files"])
        called = {name for name, _ in github.calls}
        self.assertEqual(called, {"repository_overview", "list_repository_files", "read_repository_file"})
        self.assertNotIn("read_repository_settings", called)
        self.assertNotIn("list_repository_rulesets", called)
        self.assertNotIn("read_branch_protection", called)

    def test_specialist_report_requires_file_and_non_empty_content(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "agent-report.md"
            with self.assertRaisesRegex(RuntimeError, "without producing"):
                orchestrator.read_specialist_report(path)
            path.write_text("  \n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "empty execution report"):
                orchestrator.read_specialist_report(path)
            path.write_text("# Specialist result\nPASS\n", encoding="utf-8")
            self.assertEqual(orchestrator.read_specialist_report(path), "# Specialist result\nPASS\n")

    def test_cleanup_gate_rejects_success_when_any_credential_revocation_is_pending(self):
        class FakeControlPlane:
            def close(self):
                return ["Delegated token revocation pending retry for grant abc."]

        previous = list(orchestrator.ORCHESTRATION_AUDIT)
        orchestrator.ORCHESTRATION_AUDIT.clear()
        try:
            with self.assertRaisesRegex(RuntimeError, "cannot report success"):
                orchestrator.close_control_plane_or_raise(FakeControlPlane())
            self.assertEqual(
                orchestrator.ORCHESTRATION_AUDIT[-1]["event"],
                "credential_cleanup_incomplete",
            )
            self.assertEqual(orchestrator.ORCHESTRATION_AUDIT[-1]["status"], "FAILED")
        finally:
            orchestrator.ORCHESTRATION_AUDIT[:] = previous

    def test_cleanup_gate_records_verified_success_only_after_close_succeeds(self):
        class FakeControlPlane:
            def close(self):
                return []

        previous = list(orchestrator.ORCHESTRATION_AUDIT)
        orchestrator.ORCHESTRATION_AUDIT.clear()
        try:
            orchestrator.close_control_plane_or_raise(FakeControlPlane())
            self.assertEqual(
                orchestrator.ORCHESTRATION_AUDIT[-1],
                {"event": "credential_cleanup_completed", "status": "VERIFIED"},
            )
        finally:
            orchestrator.ORCHESTRATION_AUDIT[:] = previous

    def test_success_report_uses_real_markdown_line_breaks(self):
        previous = list(orchestrator.ORCHESTRATION_AUDIT)
        orchestrator.ORCHESTRATION_AUDIT[:] = [{"event": "credential_cleanup_completed", "status": "VERIFIED"}]
        try:
            report = orchestrator.build_success_report(
                "owner/repo", "supervisor/test", "Inspect the repository.", "Inspection complete."
            )
            self.assertIn("# Gemini Helium Central Supervisor — Execution Report\n\n", report)
            self.assertIn("- Repository: owner/repo\n", report)
            self.assertIn("## Human task\n\nInspect the repository.", report)
            self.assertNotIn("\\n", report)
        finally:
            orchestrator.ORCHESTRATION_AUDIT[:] = previous

    def test_no_changes_flag_uses_a_real_newline(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "github-env"
            orchestrator.write_no_changes_flag(str(target))
            self.assertEqual(target.read_text(encoding="utf-8"), "SUPERVISOR_NO_CHANGES=true\n")

    def test_gemini_helium_success_is_accepted(self):
        with patch.object(orchestrator, "build_plan_with_gemini", return_value='{"objective":"ok"}') as gemini:
            result = orchestrator.build_plan("Inspect the repository.")
        self.assertEqual(result, '{"objective":"ok"}')
        gemini.assert_called_once()

    def test_transient_gemini_outage_retries_then_uses_preflight_fallback(self):
        with (
            patch.dict(os.environ, {"SUPERVISOR_FALLBACK_ROUTE_ID": "test-route"}),
            patch.object(orchestrator, "build_plan_with_gemini", side_effect=RuntimeError("503 UNAVAILABLE")) as gemini,
            patch.object(orchestrator, "_generate_plan_with_openai_fallback", return_value='{"objective":"fallback"}') as fallback,
            patch.object(orchestrator.time, "sleep") as sleep,
        ):
            result = orchestrator.build_plan("Inspect the repository.")
        self.assertEqual(result, '{"objective":"fallback"}')
        self.assertEqual(gemini.call_count, 4)
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [5, 15, 30])
        fallback.assert_called_once_with("Inspect the repository.")

    def test_daily_quota_uses_fallback_without_waiting_for_retries(self):
        with (
            patch.dict(os.environ, {"SUPERVISOR_FALLBACK_ROUTE_ID": "test-route"}),
            patch.object(orchestrator, "build_plan_with_gemini", side_effect=RuntimeError("429 daily quota exceeded")) as gemini,
            patch.object(orchestrator, "_generate_plan_with_openai_fallback", return_value='{"objective":"fallback"}') as fallback,
            patch.object(orchestrator.time, "sleep") as sleep,
        ):
            result = orchestrator.build_plan("Inspect the repository.")
        self.assertEqual(result, '{"objective":"fallback"}')
        gemini.assert_called_once()
        fallback.assert_called_once()
        sleep.assert_not_called()

    def test_missing_gemini_key_uses_the_preflight_fallback(self):
        with (
            patch.dict(os.environ, {"SUPERVISOR_FALLBACK_ROUTE_ID": "test-route"}),
            patch.object(orchestrator, "build_plan_with_gemini", side_effect=RuntimeError("Missing required environment variable: GEMINI_API_KEY")) as gemini,
            patch.object(orchestrator, "_generate_plan_with_openai_fallback", return_value='{"objective":"fallback"}') as fallback,
            patch.object(orchestrator.time, "sleep") as sleep,
        ):
            result = orchestrator.build_plan("Inspect the repository.")
        self.assertEqual(result, '{"objective":"fallback"}')
        gemini.assert_called_once()
        fallback.assert_called_once()
        sleep.assert_not_called()

    def test_fallback_history_preserves_supervisor_system_role(self):
        history = [
            types.Content(role="user", parts=[types.Part.from_text(text="Supervisor policy and task context.")]),
            types.Content(role="model", parts=[types.Part.from_text(text="Previous assistant reasoning.")]),
            types.Content(role="user", parts=[types.Part.from_text(text="Continue.")]),
        ]
        messages = orchestrator._fallback_messages(history)
        self.assertEqual([item["role"] for item in messages], ["system", "assistant", "user"])
        self.assertIn("Supervisor policy", messages[0]["content"])

    def test_openai_fallback_translates_tool_calls_back_to_genai_content(self):
        from types import SimpleNamespace
        call = SimpleNamespace(function=SimpleNamespace(name="read_repository_file", arguments='{"path":"README.md"}'))
        message = SimpleNamespace(content=None, tool_calls=[call])
        response = SimpleNamespace(choices=[SimpleNamespace(message=message)])
        fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=response))))
        previous_audit = list(orchestrator.ORCHESTRATION_AUDIT)
        with (
            patch("openai.OpenAI", return_value=fake_client),
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[("test-route", orchestrator.ROUTES["planner"])]),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
        ):
            try:
                result = orchestrator._generate_with_openai_fallback(
                    [types.Content(role="user", parts=[types.Part.from_text(text="Run the repository read tool.")])],
                    {},
                    "supervisor control loop",
                )
            finally:
                orchestrator.ORCHESTRATION_AUDIT[:] = previous_audit
        function_call = result.candidates[0].content.parts[0].function_call
        self.assertEqual(function_call.name, "read_repository_file")
        self.assertEqual(dict(function_call.args), {"path": "README.md"})
        kwargs = fake_client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs["tool_choice"], "auto")
        self.assertGreater(len(kwargs["tools"]), 10)

    def test_control_loop_uses_fallback_when_gemini_client_is_unavailable(self):
        sentinel = object()
        with patch.object(orchestrator, "_generate_with_openai_fallback", return_value=sentinel) as fallback:
            result = orchestrator.generate_gemini_with_retries(
                None, model="gemini-helium", contents=[], config={}, stage="supervisor control loop"
            )
        self.assertIs(result, sentinel)
        fallback.assert_called_once_with([], {}, "supervisor control loop")

    def test_non_transient_gemini_error_is_not_retried(self):
        with patch.object(
            orchestrator,
            "build_plan_with_gemini",
            side_effect=RuntimeError("invalid API key"),
        ) as gemini:
            with self.assertRaisesRegex(RuntimeError, "Gemini Helium is unavailable"):
                orchestrator.build_plan("Inspect the repository.")
        gemini.assert_called_once()

    def test_function_responses_are_grouped_in_one_supported_user_turn(self):
        content = orchestrator.build_function_response_content(
            types,
            [
                ("read_repository_file", {"content": "ok"}),
                ("list_repository_files", {"files": ["README.md"]}),
            ],
        )
        self.assertEqual(content.role, "user")
        self.assertEqual(
            [part.function_response.name for part in content.parts],
            ["read_repository_file", "list_repository_files"],
        )
        self.assertEqual(len(content.parts), 2)

    def test_function_response_builder_rejects_empty_responses(self):
        with self.assertRaisesRegex(ValueError, "At least one"):
            orchestrator.build_function_response_content(types, [])

    def test_gemini_function_tool_catalogue_is_valid_google_genai_schema(self):
        declarations = [*TOOL_DECLARATIONS, orchestrator.DELEGATE_DECLARATION]
        orchestrator.validate_gemini_tool_declarations(declarations)
        tool = types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name=item["name"],
                    description=item["description"],
                    parameters=item["parameters"],
                )
                for item in declarations
            ]
        )
        self.assertGreater(len(tool.function_declarations), 20)
        self.assertIn(
            "delegate_specialist",
            {item.name for item in tool.function_declarations},
        )
        for declaration in declarations:
            properties = declaration["parameters"].get("properties", {})
            required = declaration["parameters"].get("required", [])
            self.assertTrue(
                set(required).issubset(properties),
                f"{declaration['name']} requires undefined properties: {set(required) - set(properties)}",
            )
        delegate = orchestrator.DELEGATE_DECLARATION["parameters"]
        self.assertEqual(delegate["properties"]["work_type"]["type"], "STRING")
        self.assertNotIn("enum", delegate["properties"]["work_type"])
        self.assertIn("New categories are allowed", delegate["properties"]["work_type"]["description"])

    def test_tool_catalogue_preflight_rejects_undefined_required_parameters(self):
        malformed = [{
            "name": "broken_tool",
            "parameters": {
                "type": "OBJECT",
                "properties": {"agent_id": {"type": "STRING"}},
                "required": ["agent_id", "work_type"],
            },
        }]
        with self.assertRaisesRegex(
            ValueError,
            "broken_tool.*undefined parameter.*work_type",
        ):
            orchestrator.validate_gemini_tool_declarations(malformed)

    def test_tool_catalogue_preflight_rejects_duplicate_names(self):
        declaration = {
            "name": "duplicate_tool",
            "parameters": {"type": "OBJECT", "properties": {}, "required": []},
        }
        with self.assertRaisesRegex(ValueError, "Duplicate Gemini tool"):
            orchestrator.validate_gemini_tool_declarations([declaration, declaration])

    def test_daily_quota_is_transient_but_skips_retry_window(self):
        error = RuntimeError("429 daily quota exceeded")
        self.assertTrue(orchestrator.is_transient_provider_error(error))
        self.assertTrue(orchestrator.is_daily_quota_error(error))

    def test_transient_error_classifier_matches_preflight_markers(self):
        self.assertFalse(orchestrator.is_transient_provider_error(RuntimeError("invalid API key")))
        for marker in (
            "408", "429", "500", "502", "503", "504", "529",
            "RESOURCE_EXHAUSTED", "UNAVAILABLE", "DEADLINE_EXCEEDED",
            "TOO MANY REQUESTS", "RATE_LIMIT", "RATE-LIMITED",
            "TIMED OUT", "TIMEOUT", "CONNECTION RESET", "TEMPORARILY UNAVAILABLE",
            "DAILY QUOTA EXCEEDED",
        ):
            with self.subTest(marker=marker):
                self.assertTrue(orchestrator.is_transient_provider_error(RuntimeError(marker)))


    def test_reviewer_verdict_must_match_exact_head_sha(self):
        report = "REVIEW_VERDICT: APPROVE\nREVIEWED_SHA: abcdef1234567890\n"
        accepted, reason = orchestrator.validate_specialist_quality_report(
            "review", report, "abcdef1234567890"
        )
        self.assertTrue(accepted, reason)
        accepted, reason = orchestrator.validate_specialist_quality_report(
            "review", report, "123456abcdef7890"
        )
        self.assertFalse(accepted)
        self.assertIn("different HEAD SHA", reason)

    def test_testing_verdict_requires_real_passing_test_record(self):
        passed = (
            "TEST_VERDICT: PASS\nTESTED_SHA: abcdef1234567890\n"
            "## Checks\n- test: passed\n"
        )
        accepted, _ = orchestrator.validate_specialist_quality_report(
            "testing", passed, "abcdef1234567890"
        )
        self.assertTrue(accepted)
        skipped = passed.replace("- test: passed", "- test: skipped")
        accepted, reason = orchestrator.validate_specialist_quality_report(
            "testing", skipped, "abcdef1234567890"
        )
        self.assertFalse(accepted)
        self.assertIn("successful recorded test check", reason)

    def test_review_and_test_reports_without_verdict_are_not_accepted(self):
        for work_type in ("review", "testing"):
            accepted, reason = orchestrator.validate_specialist_quality_report(
                work_type, "# report\nLooks good.", "abcdef1234567890"
            )
            self.assertFalse(accepted)
            self.assertIn("missing", reason)



    def test_work_type_is_extensible_beyond_fixed_role_categories(self):
        properties = orchestrator.DELEGATE_DECLARATION["parameters"]["properties"]
        self.assertEqual(properties["work_type"]["type"], "STRING")
        self.assertNotIn("enum", properties["work_type"])
        self.assertIn("New categories are allowed", properties["work_type"]["description"])



    def test_failed_specialist_attempt_detects_remote_branch_changes_before_rollback(self):
        control_plane = object()
        with (
            patch.object(orchestrator, "synchronize_task_branch") as sync,
            patch.object(orchestrator, "current_head_sha", return_value="remote-commit-sha"),
            patch.object(orchestrator, "repository_changed_files", return_value=["src/partial.py"]),
        ):
            after_sha, changed = orchestrator.reconcile_failed_specialist_attempt(
                control_plane, "worker-failed", "base-sha"
            )
        sync.assert_called_once_with(control_plane, "worker-failed")
        self.assertEqual(after_sha, "remote-commit-sha")
        self.assertTrue(changed)

    def test_task_branch_rebase_conflict_is_aborted_and_reported(self):
        control_plane = type("ControlPlane", (), {"supervisor_token": "scoped-root-token"})()
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            if "rebase" in command and "--abort" not in command:
                raise orchestrator.subprocess.CalledProcessError(1, command, output="conflict", stderr="rebase conflict")
            return type("Result", (), {"returncode": 0, "stdout": ""})()
        with (
            patch.dict(os.environ, {"SUPERVISOR_BRANCH": "supervisor/test"}),
            patch.object(orchestrator.subprocess, "run", side_effect=run),
            self.assertRaisesRegex(RuntimeError, "Task branch synchronization/rebase failed"),
        ):
            orchestrator.synchronize_task_branch(control_plane, "worker-rebase")
        self.assertTrue(any(command[-1] == "--abort" for command in calls))

    def test_failed_specialist_attempt_rolls_back_with_non_force_push(self):
        before = "a" * 40
        failed = "b" * 40
        rollback = "c" * 40
        commands = []
        def run(command, **kwargs):
            commands.append(command)
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        control_plane = type("ControlPlane", (), {"supervisor_token": "scoped-root-token"})()
        with (
            patch.dict(os.environ, {"SUPERVISOR_BRANCH": "supervisor/test"}),
            patch.object(orchestrator.subprocess, "run", side_effect=run),
            patch.object(orchestrator, "current_head_sha", return_value=rollback),
        ):
            result = orchestrator.rollback_failed_specialist_attempt(
                control_plane, "worker-rollback", before, failed
            )
        self.assertEqual(result, rollback)
        self.assertTrue(any(command[:3] == ["git", "merge-base", "--is-ancestor"] for command in commands))
        self.assertTrue(any("revert" in command for command in commands))
        push = next(command for command in commands if command[:2] == ["git", "push"])
        self.assertEqual(push, ["git", "push", "origin", "HEAD:refs/heads/supervisor/test"])
        self.assertNotIn("--force", push)

    def test_failed_specialist_rollback_stops_when_revert_conflicts(self):
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            code = 1 if "revert" in command else 0
            return type("Result", (), {"returncode": code, "stdout": "", "stderr": "conflict"})()
        control_plane = type("ControlPlane", (), {"supervisor_token": "scoped-root-token"})()
        with (
            patch.dict(os.environ, {"SUPERVISOR_BRANCH": "supervisor/test"}),
            patch.object(orchestrator.subprocess, "run", side_effect=run),
            self.assertRaisesRegex(RuntimeError, "rollback conflicted"),
        ):
            orchestrator.rollback_failed_specialist_attempt(
                control_plane, "worker-rollback", "a" * 40, "b" * 40
            )
        self.assertFalse(any(command[:2] == ["git", "push"] for command in calls))
        self.assertTrue(any(command[-1] == "--abort" for command in calls))

    def test_failed_specialist_attempt_allows_fallback_only_when_remote_and_local_are_unchanged(self):
        control_plane = object()
        with (
            patch.object(orchestrator, "synchronize_task_branch") as sync,
            patch.object(orchestrator, "current_head_sha", return_value="base-sha"),
            patch.object(orchestrator, "repository_changed_files", return_value=[]),
        ):
            after_sha, changed = orchestrator.reconcile_failed_specialist_attempt(
                control_plane, "worker-failed", "base-sha"
            )
        sync.assert_called_once_with(control_plane, "worker-failed")
        self.assertEqual(after_sha, "base-sha")
        self.assertFalse(changed)

    def test_failed_specialist_reconciliation_error_prevents_fallback(self):
        with patch.object(
            orchestrator, "synchronize_task_branch",
            side_effect=RuntimeError("remote reconciliation failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "remote reconciliation failed"):
                orchestrator.reconcile_failed_specialist_attempt(
                    object(), "worker-failed", "base-sha"
                )


    def test_fallback_planning_rotates_after_503_and_accepts_second_route(self):
        from types import SimpleNamespace
        payload = {
            "objective": "test", "task_type": "inspection",
            "implementation_plan": ["inspect"], "acceptance_criteria": ["pass"],
            "likely_files": [], "delegation": [], "risks_and_gates": [],
        }
        route_a = SimpleNamespace(provider="OpenRouter", model="free-a", base_url="https://a", secret_name="OPENROUTER_API_KEY")
        route_b = SimpleNamespace(provider="NVIDIA", model="model-b", base_url="https://b", secret_name="NVIDIA_API_KEY")
        failed_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(side_effect=RuntimeError("InternalServerError: 503 UNAVAILABLE")))))
        success_response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="\x60\x60\x60json\n" + json.dumps(payload) + "\n\x60\x60\x60"))])
        success_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=success_response))))
        previous = list(orchestrator.ORCHESTRATION_AUDIT)
        orchestrator.ORCHESTRATION_AUDIT.clear()
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[("route-a", route_a), ("route-b", route_b)]),
            patch("openai.OpenAI", side_effect=[failed_client, failed_client, failed_client, success_client]),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
            patch.object(orchestrator.time, "sleep") as sleep,
        ):
            try:
                result = orchestrator._generate_plan_with_openai_fallback("Inspect the repository.")
            finally:
                audit = list(orchestrator.ORCHESTRATION_AUDIT)
                orchestrator.ORCHESTRATION_AUDIT[:] = previous
        self.assertEqual(json.loads(result)["objective"], "test")
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [5, 15])
        self.assertTrue(any(item.get("event") == "supervisor_fallback_route_rotation" for item in audit))
        success = next(item for item in audit if item.get("event") == "supervisor_fallback_succeeded")
        self.assertEqual((success["provider"], success["model"]), ("NVIDIA", "model-b"))

    def test_all_fallback_routes_fail_with_redacted_per_route_summary(self):
        from types import SimpleNamespace
        route_a = SimpleNamespace(provider="OpenRouter", model="free-a", base_url="https://a", secret_name="OPENROUTER_API_KEY")
        route_b = SimpleNamespace(provider="NVIDIA", model="model-b", base_url="https://b", secret_name="NVIDIA_API_KEY")
        failed = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(side_effect=[
            RuntimeError("404 model not found"), RuntimeError("410 route retired")
        ]))))
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[("route-a", route_a), ("route-b", route_b)]),
            patch("openai.OpenAI", return_value=failed),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
            self.assertRaisesRegex(RuntimeError, "All healthy supervisor fallback routes failed") as caught,
        ):
            orchestrator._generate_plan_with_openai_fallback("Inspect the repository.")
        message = str(caught.exception)
        self.assertIn("route-a", message)
        self.assertIn("404 model not found", message)
        self.assertIn("route-b", message)
        self.assertIn("410 route retired", message)

    def test_fallback_route_list_reads_all_configured_ids_then_single_compatibility_id(self):
        from types import SimpleNamespace
        route_a = SimpleNamespace(provider="NVIDIA", model="a")
        route_b = SimpleNamespace(provider="xKiro", model="b")
        with (
            patch.dict(os.environ, {"SUPERVISOR_FALLBACK_ROUTE_IDS": '["a","b"]', "SUPERVISOR_FALLBACK_ROUTE_ID": "a"}),
            patch.object(orchestrator, "available_executable_model_routes", return_value={"a": route_a, "b": route_b}),
            patch.object(orchestrator, "route_supports_work_type", return_value=True),
        ):
            result = orchestrator._fallback_supervisor_routes()
        self.assertEqual([item[0] for item in result], ["a", "b"])



    def test_control_loop_fallback_rotates_after_503(self):
        from types import SimpleNamespace
        route_a = SimpleNamespace(provider="OpenRouter", model="free-a", base_url="https://a", secret_name="OPENROUTER_API_KEY")
        route_b = SimpleNamespace(provider="NVIDIA", model="model-b", base_url="https://b", secret_name="NVIDIA_API_KEY")
        failed = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(side_effect=RuntimeError("InternalServerError: 503 UNAVAILABLE")))))
        success_response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="continue", tool_calls=[]))])
        success = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=success_response))))
        history = [types.Content(role="user", parts=[types.Part.from_text(text="Continue the supervisor task.")])]
        previous = list(orchestrator.ORCHESTRATION_AUDIT)
        orchestrator.ORCHESTRATION_AUDIT.clear()
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[("route-a", route_a), ("route-b", route_b)]),
            patch("openai.OpenAI", side_effect=[failed, failed, failed, success]),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
            patch.object(orchestrator.time, "sleep"),
        ):
            try:
                response = orchestrator._generate_with_openai_fallback(history, {}, "supervisor control loop")
            finally:
                audit = list(orchestrator.ORCHESTRATION_AUDIT)
                orchestrator.ORCHESTRATION_AUDIT[:] = previous
        self.assertEqual(response.text, "continue")
        self.assertTrue(any(item.get("event") == "supervisor_fallback_route_rotation" for item in audit))
        self.assertTrue(any(item.get("event") == "supervisor_fallback_succeeded" and item.get("route_id") == "route-b" for item in audit))

    def test_invalid_final_acceptance_json_rotates_to_next_route(self):
        from types import SimpleNamespace
        route_a = SimpleNamespace(provider="OpenRouter", model="free-a", base_url="https://a", secret_name="OPENROUTER_API_KEY")
        route_b = SimpleNamespace(provider="NVIDIA", model="model-b", base_url="https://b", secret_name="NVIDIA_API_KEY")
        def client_with_text(value):
            response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=value, tool_calls=[]))])
            return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=response))))
        history = [types.Content(role="user", parts=[types.Part.from_text(text="Review acceptance.")])]
        fenced = chr(96) * 3 + 'json\n{"decision":"approve"}\n' + chr(96) * 3
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[("route-a", route_a), ("route-b", route_b)]),
            patch("openai.OpenAI", side_effect=[client_with_text("not-json"), client_with_text(fenced)]),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
        ):
            response = orchestrator._generate_with_openai_fallback(history, {}, "final acceptance review")
        self.assertEqual(json.loads(orchestrator._strip_json_fence(response.text))["decision"], "approve")



if __name__ == "__main__":
    unittest.main()
