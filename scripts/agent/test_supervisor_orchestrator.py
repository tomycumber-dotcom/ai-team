"""Tests for model-agnostic dynamic supervisor routing and control-plane safety."""
from __future__ import annotations

import ast
import inspect
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from dataclasses import replace
from unittest.mock import Mock, patch

import supervisor_orchestrator as orchestrator
import config
from google.genai import types
from github_tools import TOOL_DECLARATIONS
from team_budget import RouteQuotaState, SubtaskOutcome, ProviderQuotaLedger
from github_app import GitHubAppTokenBroker, SUPERVISOR_APP_PERMISSIONS


class SupervisorAuthorityTests(unittest.TestCase):
    def test_orchestrator_initialization_uses_scoped_installation_token_for_repo_get(self):
        app_jwt = "header.payload.signature"
        installation_token = "ghs_repository_scoped_token"  # TEST_FIXTURE: dummy GitHub token only
        minimal_permissions = {"contents": "write", "metadata": "read"}
        broker = GitHubAppTokenBroker(
            app_id="123456",
            private_key="-----BEGIN PRIVATE KEY-----\nexample\n-----END PRIVATE KEY-----",  # TEST_FIXTURE: dummy PEM key only
            installation_id="987654",
        )
        requests = []

        def guarded_request(method, path, token, payload=None):
            requests.append((method, path, token, payload))
            if path.startswith("/repos/"):
                if token == app_jwt or str(token).count(".") == 2:
                    raise AssertionError("App JWT must never be sent to a /repos endpoint")
                self.assertEqual(token, installation_token)
                raise AssertionError("Orchestrator bootstrap must rely on the confirmed token scope, not GET /repos")
            if path == "/app/installations/987654":
                self.assertEqual(token, app_jwt)
                return {"permissions": dict(minimal_permissions)}
            if path == "/app/installations/987654/access_tokens":
                self.assertEqual(token, app_jwt)
                self.assertEqual((payload or {}).get("repositories"), ["repo"])
                self.assertEqual((payload or {}).get("permissions"), minimal_permissions)
                return {
                    "token": installation_token,
                    "permissions": dict(minimal_permissions),
                    "repositories": [{"id": 42, "name": "repo", "full_name": "owner/repo"}],
                }
            if path == "/installation/token":
                self.assertEqual(token, installation_token)
                return {}
            raise AssertionError(f"Unexpected mocked GitHub endpoint: {method} {path}")

        with (
            patch.object(broker, "_app_jwt", return_value=app_jwt),
            patch.object(broker, "_request", side_effect=guarded_request),
            patch.dict(os.environ, {
                "PERMISSION_SIGNING_KEY": "test-control-plane-signing-key-123456",
                "TASK_TEXT": "Offline initialization regression test",
                "GITHUB_REPOSITORY": "owner/repo",
                "SUPERVISOR_BRANCH": "ai-team/test-init",
                "AGENT_REPORT_PATH": str(Path(tempfile.gettempdir()) / f"ai-team-init-{os.getpid()}-{id(self)}.md"),
            }, clear=True),
            patch("control_plane.GitHubAppTokenBroker.from_environment", return_value=broker),
            patch.object(orchestrator, "run_gemini_supervisor", return_value="offline mocked report"),
            patch.object(orchestrator, "synchronize_task_branch"),
            patch.object(orchestrator, "repository_changed_files", return_value=[]),
        ):
            self.assertEqual(orchestrator._main_impl(), 0)

        repo_requests = [item for item in requests if item[1].startswith("/repos/")]
        self.assertEqual(repo_requests, [], "Initialization must not issue a /repos request")
        mint_requests = [item for item in requests if item[1] == "/app/installations/987654/access_tokens"]
        self.assertEqual(len(mint_requests), 1)
        self.assertEqual(mint_requests[0][3]["repositories"], ["repo"])
        self.assertEqual(mint_requests[0][3]["permissions"], minimal_permissions)
        source = inspect.getsource(orchestrator)
        self.assertNotIn("_app_jwt(", source)
        workflow = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ai-team-orchestrator.yml").read_text(encoding="utf-8")
        self.assertNotIn("_app_jwt(", workflow)
        self.assertIn("repository_names=[repo_name]", workflow)

    def setUp(self):
        orchestrator.reset_provider_usage()
        # Each test starts with an isolated route ledger; no test may inherit
        # route health or provider selection from an earlier test.
        orchestrator.QUOTA_LEDGER = None
        orchestrator.QUOTA_ROUTE_CATALOG.clear()
        orchestrator.TASK_OUTCOMES.clear()
        orchestrator.ORCHESTRATION_AUDIT.clear()
        orchestrator.RUN_TERMINAL_STATE = "PENDING"
        orchestrator.RUN_TERMINAL_ERROR = ""

    def test_part_from_text_calls_always_pass_text_as_keyword(self):
        source = inspect.getsource(orchestrator)
        tree = ast.parse(source)
        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "from_text"
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "Part"
        ]
        self.assertGreaterEqual(len(calls), 1)
        for call in calls:
            with self.subTest(line=call.lineno):
                self.assertEqual(call.args, [], "Part.from_text must not receive positional arguments")
                self.assertIn("text", {keyword.arg for keyword in call.keywords})

    def test_gemini_control_loop_retries_transient_429_without_model_fallback(self):
        class QuotaError(Exception):
            code = 429
        response = object()
        client = type("Client", (), {
            "models": type("Models", (), {
                "generate_content": Mock(side_effect=[QuotaError('429 RESOURCE_EXHAUSTED retryDelay: "5s"'), response])
            })()
        })()
        with patch.object(orchestrator.time, "sleep") as sleep:
            result = orchestrator.generate_gemini_with_retries(
                client, model="gemini-helium", contents=[], config={}, stage="test"
            )
        self.assertIs(result, response)
        self.assertEqual(client.models.generate_content.call_count, 2)
        sleep.assert_called_once_with(5)

    def test_gemini_authentication_failure_skips_retries_and_uses_dynamic_fallback(self):
        class AuthError(Exception):
            code = 401
        client = type("Client", (), {
            "models": type("Models", (), {
                "generate_content": Mock(side_effect=AuthError("invalid credential"))
            })()
        })()
        sentinel = object()
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[("coder", orchestrator.ROUTES["coder"])]),
            patch.object(orchestrator, "_generate_with_openai_fallback", return_value=sentinel) as fallback,
            patch.object(orchestrator.time, "sleep") as sleep,
        ):
            result = orchestrator.generate_gemini_with_retries(
                client, model="gemini-helium", contents=[], config={}, stage="test"
            )
        self.assertIs(result, sentinel)
        client.models.generate_content.assert_called_once()
        fallback.assert_called_once_with([], {}, "test")
        sleep.assert_not_called()

    def test_short_429_retry_delay_is_honored_but_daily_quota_fails_fast(self):
        class QuotaError(Exception):
            code = 429

        recovered = object()
        client = type("Client", (), {
            "models": type("Models", (), {
                "generate_content": Mock(side_effect=[
                    QuotaError('429 RESOURCE_EXHAUSTED retryDelay: "12s"'),
                    recovered,
                ])
            })()
        })()
        with patch.object(orchestrator.time, "sleep") as sleep:
            result = orchestrator.generate_gemini_with_retries(
                client, model="gemini-test", contents=[], config={}, stage="test-short-429"
            )
        self.assertIs(result, recovered)
        sleep.assert_called_once_with(12.0)

        daily = type("DailyQuotaError", (Exception,), {"code": 429})(
            "429 RESOURCE_EXHAUSTED: free_tier_daily quota exceeded; Please retry in 24h"
        )
        daily_client = type("Client", (), {
            "models": type("Models", (), {
                "generate_content": Mock(side_effect=daily)
            })()
        })()
        fallback = object()
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[]),
            patch.object(orchestrator, "_generate_with_openai_fallback", return_value=fallback),
            patch.object(orchestrator.time, "sleep") as daily_sleep,
        ):
            result = orchestrator.generate_gemini_with_retries(
                daily_client, model="gemini-test", contents=[], config={}, stage="test-daily-429"
            )
        self.assertIs(result, fallback)
        daily_client.models.generate_content.assert_called_once()
        daily_sleep.assert_not_called()

    def test_history_compacts_large_older_tool_results(self):
        history = [
            types.Content(
                role="user",
                parts=[types.Part.from_function_response(
                    name="list_repository_files",
                    response={"files": ["long-path-" + str(i) for i in range(2000)]},
                )],
            ),
            types.Content(role="user", parts=[types.Part.from_text(text="recent context")]),
        ]
        compacted = orchestrator.compact_history_tool_results(
            history, types, keep_recent=1, max_response_chars=200
        )
        self.assertEqual(compacted, 1)
        response = history[0].parts[0].function_response.response
        self.assertTrue(response["_truncated"])
        self.assertLessEqual(len(response["_summary"]), 200)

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
            "GEMINI_API_KEY": "gemini-secret",  # TEST_FIXTURE: dummy provider key only
            "NVIDIA_API_KEY": "nvidia-secret",  # TEST_FIXTURE: dummy provider key only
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
                if name == "list_branches":
                    return {"branches": []}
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

    def test_existing_remote_task_branch_skips_create_operation(self):
        class FakeGitHub:
            def __init__(self):
                self.calls = []
            def execute(self, name, arguments):
                self.calls.append((name, arguments))
                if name == "list_branches":
                    return {"branches": [{"name": "supervisor/existing", "commit": {"sha": "abc"}}]}
                raise AssertionError("create_task_branch must not be called for an existing remote branch")
        github = FakeGitHub()
        with patch.object(orchestrator.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout="", stderr="")):
            result = orchestrator.create_or_reuse_task_branch(github, "supervisor/existing")
        self.assertEqual(result["status"], "reused")
        self.assertEqual([name for name, _ in github.calls], ["list_branches"])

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
            self.assertIn("# Dynamic Central Supervisor — Execution Report\n\n", report)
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
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "GEMINI_HELIUM_PREFLIGHT_OK": "true"}),
            patch.object(orchestrator, "build_plan_with_gemini", return_value='{"objective":"ok"}') as gemini,
        ):
            result = orchestrator.build_plan("Inspect the repository.")
        self.assertEqual(result, '{"objective":"ok"}')
        gemini.assert_called_once()

    def test_transient_gemini_outage_retries_then_uses_preflight_fallback(self):
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "GEMINI_HELIUM_PREFLIGHT_OK": "true", "SUPERVISOR_FALLBACK_ROUTE_ID": "test-route"}),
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
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "GEMINI_HELIUM_PREFLIGHT_OK": "true", "SUPERVISOR_FALLBACK_ROUTE_ID": "test-route"}),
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
            patch.dict(os.environ, {"GEMINI_API_KEY": "", "GEMINI_HELIUM_PREFLIGHT_OK": "false", "SUPERVISOR_FALLBACK_ROUTE_ID": "test-route"}),
            patch.object(orchestrator, "build_plan_with_gemini") as gemini,
            patch.object(orchestrator, "_generate_plan_with_openai_fallback", return_value='{"objective":"fallback"}') as fallback,
            patch.object(orchestrator.time, "sleep") as sleep,
        ):
            result = orchestrator.build_plan("Inspect the repository.")
        self.assertEqual(result, '{"objective":"fallback"}')
        gemini.assert_not_called()
        fallback.assert_called_once()
        sleep.assert_not_called()

    def test_fallback_history_always_contains_a_user_message(self):
        history = [
            types.Content(role="user", parts=[types.Part.from_text(text="Supervisor policy and task context.")]),
            types.Content(role="model", parts=[types.Part.from_text(text="Previous assistant reasoning.")]),
            types.Content(role="user", parts=[types.Part.from_text(text="Continue.")]),
        ]
        messages = orchestrator._fallback_messages(history)
        self.assertEqual([item["role"] for item in messages], ["user", "assistant", "user"])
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
        self.assertEqual(
            [item["function"]["name"] for item in kwargs["tools"]],
            ["read_repository_file", "write_repository_file", "delegate_specialist"],
        )

    def test_supervisor_control_fallback_rotates_after_primary_route_503(self):
        from types import SimpleNamespace
        failed = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(side_effect=RuntimeError("InternalServerError: 503 UNAVAILABLE")))))
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="continued", tool_calls=[]))])
        success = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=response))))
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[
                ("planner", orchestrator.ROUTES["planner"]),
                ("coder", orchestrator.ROUTES["coder"]),
            ]),
            patch("openai.OpenAI", side_effect=[failed, success]),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
        ):
            result = orchestrator._generate_with_openai_fallback(
                [types.Content(role="user", parts=[types.Part.from_text(text="Continue the task.")])],
                {},
                "supervisor control loop",
            )
        self.assertEqual(result.text, "continued")

    def test_final_acceptance_invalid_json_rotates_to_next_route(self):
        from types import SimpleNamespace
        invalid_response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="not json", tool_calls=[]))])
        valid_payload = {
            "decision": "ACCEPT", "task_match": "PASS",
            "criteria_results": [{
                "criterion": "criterion", "status": "PASS",
                "evidence": {"kind": "test", "reference": "run-1", "sha": "a" * 40},
            }],
            "findings": [], "unresolved_blockers": [], "final_report": "All criteria passed with verified evidence.",
        }
        valid_response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(valid_payload), tool_calls=[]))])
        invalid = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=invalid_response))))
        valid = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=valid_response))))
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[
                ("planner", orchestrator.ROUTES["planner"]),
                ("coder", orchestrator.ROUTES["coder"]),
            ]),
            patch("openai.OpenAI", side_effect=[invalid, valid]),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
        ):
            result = orchestrator._generate_with_openai_fallback(
                [types.Content(role="user", parts=[types.Part.from_text(text="Review acceptance.")])],
                {},
                "final acceptance review",
                acceptance_context={
                    "acceptance_criteria": ["criterion"],
                    "expected_sha": "a" * 40,
                    "verified_evidence": {"run-1": "test"},
                },
            )
        self.assertEqual(json.loads(result.text)["decision"], "ACCEPT")

    def test_final_acceptance_schema_instructions_are_shared_by_prompt_and_fallback(self):
        instructions = orchestrator.final_acceptance_schema_instructions()
        self.assertIn('"final_report"', instructions)
        self.assertIn('"required"', instructions)
        for field in orchestrator.FINAL_ACCEPTANCE_SCHEMA["required"]:
            self.assertIn(field, instructions)

    def test_final_acceptance_fallback_rotates_when_final_report_is_missing(self):
        from types import SimpleNamespace
        sha = "a" * 40
        incomplete = {
            "decision": "REVISE", "task_match": "FAIL", "criteria_results": [],
            "findings": [], "unresolved_blockers": [],
        }
        complete = {
            "decision": "REVISE", "task_match": "FAIL",
            "criteria_results": [{
                "criterion": "criterion", "status": "FAIL",
                "evidence": {"kind": "test", "reference": "run-1", "sha": sha},
            }],
            "findings": ["insufficient evidence"], "unresolved_blockers": ["review incomplete"],
            "final_report": "Acceptance was not established; work remains blocked.",
        }
        def fake_client(payload):
            response = SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(content=json.dumps(payload), tool_calls=[])
            )])
            return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
                create=Mock(return_value=response)
            )))
        clients = [fake_client(incomplete), fake_client(complete)]
        routes = [("planner", orchestrator.ROUTES["planner"]), ("coder", orchestrator.ROUTES["coder"])]
        context = {
            "acceptance_criteria": ["criterion"],
            "expected_sha": sha,
            "verified_evidence": {"run-1": "test"},
        }
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=routes),
            patch("openai.OpenAI", side_effect=clients),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
        ):
            result = orchestrator._generate_with_openai_fallback(
                [], {}, "final acceptance review", acceptance_context=context
            )
        self.assertEqual(json.loads(result.text)["final_report"], complete["final_report"])
        self.assertEqual(clients[0].chat.completions.create.call_count, 1)
        self.assertEqual(clients[1].chat.completions.create.call_count, 1)
        first_messages = clients[0].chat.completions.create.call_args.kwargs["messages"]
        self.assertIn("final_report", json.dumps(first_messages))
        serialized_messages = first_messages[0]["content"]
        self.assertIn("final_report", serialized_messages)
        self.assertIn("criteria_results", serialized_messages)
        self.assertIn("required", serialized_messages)

    def test_final_acceptance_fallback_fails_cleanly_when_all_routes_return_incomplete_json(self):
        from types import SimpleNamespace
        incomplete = {"decision": "REVISE"}
        clients = []
        for _ in range(2):
            response = SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(content=json.dumps(incomplete), tool_calls=[])
            )])
            clients.append(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
                create=Mock(return_value=response)
            ))))
        routes = [("planner", orchestrator.ROUTES["planner"]), ("coder", orchestrator.ROUTES["coder"])]
        context = {
            "acceptance_criteria": ["criterion"],
            "expected_sha": "a" * 40,
            "verified_evidence": {"run-1": "test"},
        }
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=routes),
            patch("openai.OpenAI", side_effect=clients),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
            self.assertRaisesRegex(RuntimeError, "All healthy supervisor routes failed.*final acceptance review"),
        ):
            orchestrator._generate_with_openai_fallback(
                [], {}, "final acceptance review", acceptance_context=context
            )

    def test_planning_fallback_attaches_complete_plan_schema(self):
        from types import SimpleNamespace
        plan = {
            "objective": "x", "task_type": "implementation", "implementation_plan": ["x"],
            "acceptance_criteria": ["x"], "likely_files": [], "delegation": [], "risks_and_gates": [],
        }
        response = SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=json.dumps(plan))
        )])
        fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=Mock(return_value=response)
        )))
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[
                ("planner", orchestrator.ROUTES["planner"])
            ]),
            patch("openai.OpenAI", return_value=fake),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
        ):
            orchestrator._generate_plan_with_openai_fallback("task")
        messages = fake.chat.completions.create.call_args.kwargs["messages"]
        self.assertIn("implementation_plan", json.dumps(messages))
        self.assertIn("risks_and_gates", json.dumps(messages))

    def test_planning_fallback_reports_each_failed_route(self):
        from types import SimpleNamespace
        first = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(side_effect=RuntimeError("503 UNAVAILABLE")))))
        second = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(side_effect=RuntimeError("429 quota exhausted")))))
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[
                ("planner", orchestrator.ROUTES["planner"]),
                ("coder", orchestrator.ROUTES["coder"]),
            ]),
            patch("openai.OpenAI", side_effect=[first, second]),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
        ):
            with self.assertRaisesRegex(RuntimeError, "planner .*503 UNAVAILABLE.*coder .*429 quota exhausted"):
                orchestrator._generate_plan_with_openai_fallback("Implement the task.")

    def test_control_loop_uses_fallback_when_gemini_client_is_unavailable(self):
        sentinel = object()
        with patch.object(orchestrator, "_generate_with_openai_fallback", return_value=sentinel) as fallback:
            result = orchestrator.generate_gemini_with_retries(
                None, model="gemini-helium", contents=[], config={}, stage="supervisor control loop"
            )
        self.assertIs(result, sentinel)
        fallback.assert_called_once_with([], {}, "supervisor control loop", None)

    def test_non_transient_gemini_error_is_not_retried_before_dynamic_fallback(self):
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "GEMINI_HELIUM_PREFLIGHT_OK": "true"}),
            patch.object(orchestrator, "build_plan_with_gemini", side_effect=RuntimeError("invalid API key")) as gemini,
            patch.object(orchestrator, "_fallback_supervisor_routes", side_effect=RuntimeError("No healthy credentialed tool-calling model routes are available")),
        ):
            with self.assertRaisesRegex(RuntimeError, "No healthy credentialed tool-calling model routes"):
                orchestrator.build_plan("Inspect the repository.")
        gemini.assert_called_once()

    def test_single_fallback_message_never_becomes_system_only(self):
        from types import SimpleNamespace
        system_only = SimpleNamespace(
            role="system",
            parts=[SimpleNamespace(text="Only the initial system context.")],
        )
        messages = orchestrator._fallback_messages([system_only])
        self.assertEqual(messages[0]["role"], "user")
        self.assertTrue(any(item["role"] == "user" for item in messages))
        assistant_only = SimpleNamespace(
            role="model",
            parts=[SimpleNamespace(text="Assistant history only.")],
        )
        assistant_messages = orchestrator._fallback_messages([assistant_only])
        self.assertEqual([item["role"] for item in assistant_messages], ["assistant", "user"])

    def test_fallback_pool_includes_xkiro_without_planning_tags(self):
        routes = {"coder": orchestrator.ROUTES["coder"]}
        with (
            patch.object(orchestrator, "QUOTA_LEDGER", None),
            patch.object(orchestrator, "QUOTA_ROUTE_CATALOG", {}),
            patch.dict(os.environ, {"SUPERVISOR_FALLBACK_ROUTE_IDS": "[]", "SUPERVISOR_FALLBACK_ROUTE_ID": ""}),
            patch.object(orchestrator, "available_executable_model_routes", return_value=routes),
        ):
            selected = orchestrator._fallback_supervisor_routes()
        self.assertEqual([route_id for route_id, _route in selected], ["coder"])
        self.assertEqual(selected[0][1].provider, "xKiro")

    def test_fallback_pool_ranks_planning_fit_before_generic_tool_routes(self):
        routes = {"coder": orchestrator.ROUTES["coder"], "planner": orchestrator.ROUTES["planner"]}
        with (
            patch.object(orchestrator, "QUOTA_LEDGER", None),
            patch.object(orchestrator, "QUOTA_ROUTE_CATALOG", {}),
            patch.dict(os.environ, {"SUPERVISOR_FALLBACK_ROUTE_IDS": '["coder","planner"]', "SUPERVISOR_FALLBACK_ROUTE_ID": "coder"}),
            patch.object(orchestrator, "available_executable_model_routes", return_value=routes),
        ):
            selected = orchestrator._fallback_supervisor_routes()
        self.assertEqual([route_id for route_id, _route in selected], ["planner", "coder"])

    def test_missing_gemini_key_executes_xkiro_for_planning(self):
        from types import SimpleNamespace
        plan = {
            "objective": "Complete the requested work",
            "task_type": "implementation",
            "implementation_plan": ["Inspect", "Implement"],
            "acceptance_criteria": ["Tests pass"],
            "likely_files": ["README.md"],
            "delegation": ["coder"],
            "risks_and_gates": ["No main writes"],
        }
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(plan)))])
        fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=response))))
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "", "GEMINI_HELIUM_PREFLIGHT_OK": "false"}),
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[("coder", orchestrator.ROUTES["coder"])]),
            patch("openai.OpenAI", return_value=fake_client),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
            patch.object(orchestrator, "build_plan_with_gemini") as gemini,
        ):
            result = orchestrator.build_plan("Implement the task.")
        self.assertIn("Complete the requested work", result)
        gemini.assert_not_called()
        self.assertEqual(fake_client.chat.completions.create.call_args.kwargs["model"], orchestrator.ROUTES["coder"].model)

    def test_missing_gemini_key_executes_xkiro_for_supervisor_control(self):
        from types import SimpleNamespace
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Supervisor task completed.", tool_calls=[]))])
        fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=response))))
        previous = list(orchestrator.ORCHESTRATION_AUDIT)
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "", "GEMINI_HELIUM_PREFLIGHT_OK": "false"}),
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[("coder", orchestrator.ROUTES["coder"])]),
            patch("openai.OpenAI", return_value=fake_client),
            patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
        ):
            try:
                result = orchestrator.generate_gemini_with_retries(
                    None,
                    model="unused",
                    contents=[types.Content(role="user", parts=[types.Part.from_text(text="Run supervisor tools.")])],
                    config={},
                    stage="supervisor control loop",
                )
            finally:
                events = list(orchestrator.ORCHESTRATION_AUDIT)
                orchestrator.ORCHESTRATION_AUDIT[:] = previous
        self.assertEqual(result.text, "Supervisor task completed.")
        self.assertTrue(any(
            event.get("event") == "supervisor_fallback_used"
            and event.get("provider") == "xKiro"
            and event.get("model") == orchestrator.ROUTES["coder"].model
            for event in events
        ))

    def _provider_test_routes(self):
        base = orchestrator.ROUTES["planner"]
        return {
            "gemini-plan": replace(base, provider="Gemini", secret_name="GEMINI_API_KEY"),
            "xkiro-plan": replace(base, provider="xKiro", secret_name="XKIRO_API_KEY"),
        }

    def test_consecutive_specialist_assignments_spread_across_providers(self):
        orchestrator.reset_provider_usage()
        routes = self._provider_test_routes()
        orchestrator.record_provider_use("Gemini")
        first = orchestrator._rank_specialist_routes("planning", "gemini-plan", [], routes)[0]
        self.assertEqual(first, "xkiro-plan")
        orchestrator.record_provider_use(routes[first].provider, kind="delegations")
        second = orchestrator._rank_specialist_routes("planning", "xkiro-plan", [], routes)[0]
        self.assertEqual(second, "gemini-plan")
        usage = orchestrator.provider_usage_snapshot()
        self.assertEqual(usage["Gemini"]["calls"], 1)
        self.assertEqual(usage["xKiro"]["delegations"], 1)

    def test_fallback_rotation_prefers_different_provider_after_429_and_503(self):
        from types import SimpleNamespace
        routes = [
            ("gemini-primary", replace(orchestrator.ROUTES["planner"], provider="Gemini", model="gemini-primary")),
            ("gemini-secondary", replace(orchestrator.ROUTES["planner"], provider="Gemini", model="gemini-secondary")),
            ("nvidia-route", replace(orchestrator.ROUTES["planner"], provider="NVIDIA", model="nvidia-model")),
        ]
        for error_text in ("429 RESOURCE_EXHAUSTED", "503 UNAVAILABLE"):
            with self.subTest(error=error_text):
                orchestrator.reset_provider_usage()
                orchestrator.ORCHESTRATION_AUDIT.clear()
                failed = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
                    create=Mock(side_effect=RuntimeError(error_text))
                )))
                response = SimpleNamespace(choices=[SimpleNamespace(
                    message=SimpleNamespace(content="fallback succeeded", tool_calls=[])
                )])
                succeeded = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
                    create=Mock(return_value=response)
                )))
                with (
                    patch.object(orchestrator, "_fallback_supervisor_routes", return_value=list(routes)),
                    patch("openai.OpenAI", side_effect=[failed, succeeded]),
                    patch.object(orchestrator, "provider_secret_value", return_value="test-secret"),
                ):
                    result = orchestrator._generate_with_openai_fallback(
                        [types.Content(role="user", parts=[types.Part.from_text(text="continue")])],
                        {}, "supervisor control loop",
                    )
                self.assertEqual(result.text, "fallback succeeded")
                self.assertEqual(succeeded.chat.completions.create.call_args.kwargs["model"], "nvidia-model")
                self.assertEqual(orchestrator.provider_usage_snapshot()["NVIDIA"]["calls"], 1)
                rotations = [
                    event for event in orchestrator.ORCHESTRATION_AUDIT
                    if event.get("event") == "supervisor_route_rotation"
                    and event.get("stage") == "supervisor control loop"
                ]
                self.assertTrue(rotations)
                self.assertEqual(rotations[-1]["to_provider"], "NVIDIA")

    def test_single_healthy_provider_remains_eligible_without_diversity_alternative(self):
        orchestrator.reset_provider_usage()
        routes = self._provider_test_routes()
        routes = {
            "gemini-one": routes["gemini-plan"],
            "gemini-two": replace(routes["gemini-plan"], model="gemini-secondary"),
        }
        orchestrator.record_provider_use("Gemini")
        ranked = orchestrator._rank_specialist_routes("planning", "gemini-one", [], routes)
        self.assertEqual(set(ranked), {"gemini-one", "gemini-two"})
        self.assertEqual(len(ranked), 2)

    def test_missing_specialist_route_is_reranked_to_a_healthy_tool_route(self):
        routes = {"coder": orchestrator.ROUTES["coder"], "planner": orchestrator.ROUTES["planner"]}
        selected = orchestrator._rank_specialist_routes("implementation", "removed-route", [], routes)
        self.assertEqual(selected[0], "coder")
        self.assertIn("planner", selected)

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
            "## Checks\n- test: passed\n"
            "TEST_VERDICT: PASS\nTESTED_SHA: abcdef1234567890"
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
            patch.object(orchestrator, "current_head_sha", side_effect=[failed, rollback]),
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
            patch.object(orchestrator, "current_head_sha", return_value="b" * 40),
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


    def test_minimal_preflight_keeps_other_providers_as_lazy_control_loop_candidates(self):
        preflight = replace(orchestrator.ROUTES["planner"], provider="ProviderA", model="preflight")
        lazy_b = replace(orchestrator.ROUTES["planner"], provider="ProviderB", model="backup-b")
        lazy_c = replace(orchestrator.ROUTES["planner"], provider="ProviderC", model="backup-c")
        orchestrator.initialize_quota_ledger(
            {"preflight": preflight, "lazy-b": lazy_b, "lazy-c": lazy_c},
            preflight_route_ids={"preflight"},
        )
        normal_pool = orchestrator._fallback_supervisor_routes()
        lazy_pool = orchestrator._fallback_supervisor_routes(include_lazy=True)
        self.assertEqual([route_id for route_id, _ in normal_pool], ["preflight"])
        self.assertEqual({route_id for route_id, _ in lazy_pool}, {"preflight", "lazy-b", "lazy-c"})

    def test_exhausted_route_is_not_reintroduced_when_ledger_ranking_is_empty(self):
        exhausted = replace(orchestrator.ROUTES["planner"], provider="ProviderA", model="exhausted", token_budget=60000)
        ledger = orchestrator.initialize_quota_ledger(
            {"only-route": exhausted},
            preflight_route_ids={"only-route"},
        )
        ledger.routes["only-route"].tokens_used = 218678
        with (
            patch("openai.OpenAI") as openai_client,
            self.assertRaisesRegex(RuntimeError, "budget_exhausted_no_backup_route"),
        ):
            orchestrator._generate_with_openai_fallback(
                [types.Content(role="user", parts=[types.Part.from_text(text="continue")])],
                {},
                "supervisor control loop",
            )
        openai_client.assert_not_called()
        self.assertGreater(ledger.routes["only-route"].tokens_used, ledger.routes["only-route"].token_budget)

    def test_history_compaction_bounds_native_genai_context_and_keeps_summary(self):
        history = [
            types.Content(role="user", parts=[types.Part.from_text(text="P" * 40000)]),
            *[
                types.Content(role="model", parts=[types.Part.from_text(text=f"Round {index} " + ("detail " * 100))])
                for index in range(12)
            ],
        ]
        compacted = orchestrator.compact_history_tool_results(history, types, keep_recent=8)
        self.assertGreaterEqual(compacted, 2)
        self.assertEqual(len(history), 10)
        self.assertLessEqual(len(history[0].parts[0].text), 32000)
        self.assertIn("COMPACTED PRIOR EXECUTION HISTORY", history[1].parts[0].text)
        self.assertIn("Round 11", history[-1].parts[0].text)

    def test_budget_gate_prevents_request_that_would_exceed_route_cap(self):
        route_a = replace(orchestrator.ROUTES["planner"], provider="ProviderA", model="large-context", token_budget=60000)
        route_b = replace(orchestrator.ROUTES["planner"], provider="ProviderB", model="backup", token_budget=60000)
        ledger = orchestrator.initialize_quota_ledger(
            {"route-a": route_a, "route-b": route_b},
            preflight_route_ids={"route-a"},
        )
        ledger.routes["route-a"].tokens_used = 50000
        contents = [types.Content(role="user", parts=[types.Part.from_text(text="x" * 50000)])]
        response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="backup completed", tool_calls=[]))],
            usage=SimpleNamespace(total_tokens=1000),
        )
        backup_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=response))))
        with (
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[("route-a", route_a), ("route-b", route_b)]),
            patch("openai.OpenAI", return_value=backup_client) as openai_client,
            patch.object(orchestrator, "provider_secret_value", return_value="mock-key"),
        ):
            result = orchestrator._generate_with_openai_fallback(contents, {}, "supervisor control loop")
        self.assertIn("backup completed", result.text)
        self.assertEqual(ledger.routes["route-a"].tokens_used, 50000)
        self.assertLessEqual(ledger.routes["route-a"].tokens_used, 60000)
        self.assertEqual(ledger.routes["route-a"].requests_used, 0)
        self.assertEqual(ledger.routes["route-b"].requests_used, 1)
        self.assertEqual(openai_client.call_count, 1)

    def test_timeout_rotates_to_another_provider_without_retrying_same_provider(self):
        route_a = replace(orchestrator.ROUTES["planner"], provider="ProviderA", model="primary")
        route_a_alt = replace(orchestrator.ROUTES["planner"], provider="ProviderA", model="alternate")
        route_b = replace(orchestrator.ROUTES["planner"], provider="ProviderB", model="backup")
        class APITimeoutError(Exception):
            pass
        failed_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=Mock(side_effect=APITimeoutError("Request timed out."))
        )))
        success_response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="backup route succeeded", tool_calls=[]))]
        )
        backup_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=Mock(return_value=success_response)
        )))
        failed_providers = set()
        with (
            patch.object(orchestrator, "QUOTA_LEDGER", None),
            patch.object(orchestrator, "QUOTA_ROUTE_CATALOG", {}),
            patch.object(orchestrator, "SUPERVISOR_FAILED_PROVIDERS", failed_providers),
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[
                ("provider-a", route_a), ("provider-a-alt", route_a_alt), ("provider-b", route_b),
            ]),
            patch("openai.OpenAI", side_effect=[failed_client, backup_client]) as openai_client,
            patch.object(orchestrator, "provider_secret_value", return_value="mock-key"),
        ):
            result = orchestrator._generate_with_openai_fallback(
                [types.Content(role="user", parts=[types.Part.from_text(text="Continue the task.")])],
                {},
                "supervisor control loop",
            )
        self.assertIn("backup route succeeded", result.text)
        self.assertEqual(openai_client.call_count, 2)
        failed_client.chat.completions.create.assert_called_once()
        backup_client.chat.completions.create.assert_called_once()
        self.assertIn("providera", failed_providers)

    def test_fallback_messages_keep_initial_context_and_bound_history_growth(self):
        history = [
            types.Content(role="user", parts=[types.Part.from_text(text="Initial task and policy context.")]),
            *[
                types.Content(role="model", parts=[types.Part.from_text(text=f"Round {index} " + ("detail " * 1000))])
                for index in range(12)
            ],
        ]
        messages = orchestrator._fallback_messages(history)
        self.assertEqual(len(messages), 10)
        self.assertIn("Initial task and policy context", messages[0]["content"])
        self.assertIn("Round 11", messages[-1]["content"])
        self.assertNotIn("Round 1 detail", messages[1]["content"])

    def test_terminal_report_records_failed_control_loop_after_completed_setup(self):
        previous_state = orchestrator.RUN_TERMINAL_STATE
        previous_error = orchestrator.RUN_TERMINAL_ERROR
        previous_outcomes = list(orchestrator.TASK_OUTCOMES)
        previous_audit = list(orchestrator.ORCHESTRATION_AUDIT)
        try:
            orchestrator.TASK_OUTCOMES[:] = [SubtaskOutcome(
                subtask_id="layer1-planning", title="Planning", layer="supervisor",
                assigned_route="planner", provider="ProviderA", state="COMPLETED",
            )]
            orchestrator.ORCHESTRATION_AUDIT[:] = []
            orchestrator.RUN_TERMINAL_STATE = "PARTIAL"
            orchestrator.RUN_TERMINAL_ERROR = "APITimeoutError: Request timed out."
            with tempfile.TemporaryDirectory() as directory:
                md = Path(directory) / "TASK_STATUS_REPORT.md"
                js = Path(directory) / "task_status.json"
                with patch.dict(os.environ, {
                    "AGENT_REPORT_PATH": str(md),
                    "TASK_STATUS_JSON_PATH": str(js),
                    "GITHUB_STEP_SUMMARY": "",
                    "GITHUB_REPOSITORY": "owner/repo",
                    "SUPERVISOR_BRANCH": "feature/test",
                    "TASK_TEXT": "offline report regression",
                    "AI_TEAM_CACHE_DIR": str(Path(directory) / "cache"),
                }, clear=False):
                    with patch.object(orchestrator, "repository_changed_files", return_value=[]):
                        orchestrator._write_terminal_status("owner/repo", "offline report regression")
                markdown = md.read_text(encoding="utf-8")
                payload = json.loads(js.read_text(encoding="utf-8"))
                self.assertNotIn("Incomplete / Blocked / Failed Subtasks (0)", markdown)
                self.assertIn("Incomplete / Blocked / Failed Subtasks (1)", markdown)
                failed = next(item for item in payload["subtasks"] if item["subtask_id"] == "supervisor-control-loop")
                self.assertEqual(failed["state"], "FAILED")
                self.assertIn("APITimeoutError", failed["blocker_or_error"])
        finally:
            orchestrator.RUN_TERMINAL_STATE = previous_state
            orchestrator.RUN_TERMINAL_ERROR = previous_error
            orchestrator.TASK_OUTCOMES[:] = previous_outcomes
            orchestrator.ORCHESTRATION_AUDIT[:] = previous_audit




class Phase15RegressionTests(unittest.TestCase):
    def test_supervisor_call_cap_is_12_for_simple_and_45_otherwise(self):
        self.assertEqual(orchestrator._supervisor_tool_call_limit("simple"), 12)
        self.assertEqual(orchestrator._supervisor_tool_call_limit("medium"), 45)
        self.assertEqual(orchestrator._supervisor_tool_call_limit("complex"), 45)

    def test_no_staged_changes_skip_commit_without_exit_128(self):
        clean = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(orchestrator.subprocess, "run", return_value=clean) as run:
            self.assertFalse(orchestrator._commit_staged_changes("offline-test", env={}))
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], ["git", "diff", "--cached", "--quiet"])

    def test_staged_changes_commit_once(self):
        changed = SimpleNamespace(returncode=1, stdout="", stderr="")
        committed = SimpleNamespace(returncode=0, stdout="ok", stderr="")
        with patch.object(orchestrator.subprocess, "run", side_effect=[changed, committed]) as run:
            self.assertTrue(orchestrator._commit_staged_changes("offline-test", env={}))
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[0][0:3], ["git", "-c", "core.hooksPath=/dev/null"])

    def test_existing_local_task_branch_skips_github_create(self):
        github = Mock()
        with patch.object(orchestrator.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")):
            result = orchestrator.create_or_reuse_task_branch(github, "phase15/existing")
        self.assertEqual(result["status"], "reused")
        github.execute.assert_not_called()



class Phase18SimpleToolAllowlistTests(unittest.TestCase):
    def test_simple_complexity_has_exact_positive_allowlist(self):
        expected = {
            "write_repository_file", "read_repository_file", "delegate_specialist",
        }
        declarations = orchestrator._supervisor_tool_declarations("simple")
        self.assertEqual({item["name"] for item in declarations}, expected)
        self.assertEqual(len(declarations), len(expected))

    def test_medium_and_complex_keep_every_original_declaration(self):
        full = {
            item["name"] for item in [*TOOL_DECLARATIONS, orchestrator.DELEGATE_DECLARATION]
        }
        for complexity in ("medium", "complex"):
            with self.subTest(complexity=complexity):
                self.assertEqual(
                    {item["name"] for item in orchestrator._supervisor_tool_declarations(complexity)},
                    full,
                )

    def test_simple_instruction_enforces_fast_lane_and_preserves_other_caps(self):
        source = inspect.getsource(orchestrator.run_gemini_supervisor)
        self.assertIn("delegate at most once for implementation", source)
        self.assertIn("Never run scout, review-gate-1, review-gate-2, or an LLM testing-gate.", source)
        self.assertIn("at most 3 distinct files", source)
        self.assertIn("py_compile and unittest only", source)
        self.assertEqual(orchestrator._supervisor_tool_call_limit("simple"), 12)
        self.assertEqual(orchestrator._supervisor_tool_call_limit("medium"), 45)
        self.assertEqual(orchestrator._supervisor_tool_call_limit("complex"), 45)



class Phase24SupervisorArgsAndLoopGuardTests(unittest.TestCase):
    def test_json_object_string_tool_args_are_coerced_to_dict(self):
        raw = json.dumps({"path": "demo/math_utils.py", "content": "VALUE = 1"})
        result = orchestrator._coerce_function_call_args(raw)
        self.assertEqual(result, {"path": "demo/math_utils.py", "content": "VALUE = 1"})
        self.assertIsInstance(result, dict)
        part = types.Part.from_function_call(name="write_repository_file", args=result)
        self.assertEqual(dict(part.function_call.args), result)

    def test_malformed_json_tool_args_remain_invalid_for_function_call_validation(self):
        malformed = '{"path": '
        result = orchestrator._coerce_function_call_args(malformed)
        self.assertEqual(result, malformed)
        with self.assertRaises(Exception):
            types.Part.from_function_call(name="write_repository_file", args=result)

    def test_repeated_simple_tool_call_rotates_to_next_healthy_supervisor_route(self):
        original_complexity = orchestrator.CURRENT_TASK_COMPLEXITY
        original_active = orchestrator.ACTIVE_SUPERVISOR_ROUTE_ID
        original_failed = set(orchestrator.FAILED_SUPERVISOR_ROUTE_IDS)
        original_last = orchestrator.SIMPLE_SUPERVISOR_LAST_CALL
        original_count = orchestrator.SIMPLE_SUPERVISOR_REPEAT_COUNT
        original_audit = list(orchestrator.ORCHESTRATION_AUDIT)
        route_a = SimpleNamespace(provider="provider-a", model="model-a")
        route_b = SimpleNamespace(provider="provider-b", model="model-b")
        try:
            orchestrator.CURRENT_TASK_COMPLEXITY = "simple"
            orchestrator.ACTIVE_SUPERVISOR_ROUTE_ID = "route-a"
            orchestrator.FAILED_SUPERVISOR_ROUTE_IDS.clear()
            orchestrator.SIMPLE_SUPERVISOR_LAST_CALL = None
            orchestrator.SIMPLE_SUPERVISOR_REPEAT_COUNT = 0
            orchestrator.ORCHESTRATION_AUDIT.clear()
            args = {"path": "demo/math_utils.py", "content": "VALUE = 1"}
            with patch.object(
                orchestrator, "_fallback_supervisor_routes",
                return_value=[("route-a", route_a), ("route-b", route_b)],
            ):
                self.assertFalse(orchestrator._record_simple_supervisor_tool_call("write_repository_file", args))
                self.assertTrue(orchestrator._record_simple_supervisor_tool_call("write_repository_file", dict(reversed(list(args.items())))))
            self.assertIn("route-a", orchestrator.FAILED_SUPERVISOR_ROUTE_IDS)
            self.assertIsNone(orchestrator.ACTIVE_SUPERVISOR_ROUTE_ID)
            event = next(
                item for item in orchestrator.ORCHESTRATION_AUDIT
                if item.get("event") == "simple_supervisor_stuck_route_rotation"
            )
            self.assertEqual(event["from_route"], "route-a")
            self.assertEqual(event["to_route"], "route-b")
        finally:
            orchestrator.CURRENT_TASK_COMPLEXITY = original_complexity
            orchestrator.ACTIVE_SUPERVISOR_ROUTE_ID = original_active
            orchestrator.FAILED_SUPERVISOR_ROUTE_IDS.clear()
            orchestrator.FAILED_SUPERVISOR_ROUTE_IDS.update(original_failed)
            orchestrator.SIMPLE_SUPERVISOR_LAST_CALL = original_last
            orchestrator.SIMPLE_SUPERVISOR_REPEAT_COUNT = original_count
            orchestrator.ORCHESTRATION_AUDIT[:] = original_audit

if __name__ == "__main__":
    unittest.main()


class PhaseTwoQuotaAndLayerRoutingTests(unittest.TestCase):
    def setUp(self):
        orchestrator.reset_provider_usage()
        orchestrator.TASK_OUTCOMES.clear()
        orchestrator.ORCHESTRATION_AUDIT.clear()
        orchestrator.LAST_PROVIDER_USED = None
        orchestrator.initialize_quota_ledger({})

    def _route(self, provider, model, tier=2, work_types=("planning", "inspection", "implementation", "review", "testing")):
        return replace(
            orchestrator.ROUTES["planner"],
            provider=provider,
            model=model,
            secret_name=(provider.upper().replace("-", "_") + "_API_KEY"),
            quality_tier=tier,
            token_budget=1000,
            request_budget=10,
            capabilities=("planning", "reasoning", "tool_calling", "coding", "code_generation", "code_review", "testing", "test_analysis"),
            task_types=tuple(work_types),
            context_window=64000,
        )

    def test_layer1_uses_strongest_healthy_non_gemini_when_gemini_quarantined(self):
        routes = {
            "gemini-route": self._route("Gemini", "gemini-pro", 3, ("planning",)),
            "nvidia-route": self._route("NVIDIA", "nvidia-strong", 3, ("planning",)),
            "groq-route": self._route("Groq", "groq-small", 1, ("planning",)),
        }
        ledger = orchestrator.initialize_quota_ledger(routes)
        ledger.record_call("gemini-route", success=False, error_code="429_DAILY", daily_quota_hit=True)
        winner = ledger.rank_for_layer("supervisor", work_type="planning", required_capabilities={"tool_calling"})[0]
        self.assertEqual(winner.route_id, "nvidia-route")

    def test_layer2_prefers_lightest_high_budget_inspection_route(self):
        routes = {
            "heavy": self._route("NVIDIA", "large-reviewer", 3, ("inspection",)),
            "light": self._route("Groq", "small-inspector", 1, ("inspection",)),
        }
        ledger = orchestrator.initialize_quota_ledger(routes)
        ledger.routes["light"].token_budget = 10000
        winner = ledger.rank_for_layer("support_team", work_type="inspection", required_capabilities={"tool_calling"})[0]
        self.assertEqual(winner.route_id, "light")

    def test_layer2_patch_verification_uses_ranked_support_route(self):
        routes = {
            "worker": self._route("Gemini", "coder-model", 3, ("implementation",)),
            "support-light": self._route("Groq", "light-inspector", 1, ("inspection",)),
            "support-heavy": self._route("NVIDIA", "heavy-inspector", 3, ("inspection",)),
        }
        orchestrator.initialize_quota_ledger(routes)
        from types import SimpleNamespace
        response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="No integration conflicts identified; run offline tests."))],
            usage=SimpleNamespace(total_tokens=321),
        )
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=response))))
        with (
            patch("openai.OpenAI", return_value=client),
            patch.object(orchestrator, "current_change_diff", return_value="diff --git a/a.py b/a.py"),
        ):
            result = orchestrator._support_patch_verification(
                "worker-1", "worker report", ["a.py"], "a" * 40, avoid_provider="Gemini"
            )
        self.assertIn("No integration conflicts", result)
        self.assertEqual(orchestrator.QUOTA_LEDGER.routes["support-light"].requests_used, 1)
        self.assertEqual(orchestrator.QUOTA_LEDGER.routes["support-light"].tokens_used, 321)
        self.assertEqual(orchestrator.TASK_OUTCOMES[-1].provider, "Groq")

    def test_layer3_review_prefers_a_different_provider(self):
        routes = {
            "gemini-review": self._route("Gemini", "review-model", 3, ("review",)),
            "nvidia-review": self._route("NVIDIA", "review-model-alt", 3, ("review",)),
        }
        orchestrator.initialize_quota_ledger(routes)
        orchestrator.LAST_PROVIDER_USED = "Gemini"
        ranked = orchestrator._rank_specialist_routes("review", "gemini-review", [], routes)
        self.assertEqual(ranked[0], "nvidia-review")

    def test_same_model_cross_provider_is_independent_and_first_fallback(self):
        for error_code, daily in (("503", False), ("429_DAILY", True)):
            with self.subTest(error_code=error_code):
                routes = {
                    "provider-a": self._route("ProviderA", "shared-model", 2, ("implementation",)),
                    "provider-a-alt": self._route("ProviderA", "other-model", 2, ("implementation",)),
                    "provider-b": self._route("ProviderB", "shared-model", 2, ("implementation",)),
                }
                ledger = orchestrator.initialize_quota_ledger(routes)
                ledger.record_call(
                    "provider-a", success=False, error_code=error_code,
                    daily_quota_hit=daily,
                )
                ranked = ledger.rank_for_layer(
                    "worker_team", work_type="implementation", avoid_provider="ProviderA"
                )
                self.assertEqual(ranked[0].route_id, "provider-b")
                self.assertIsNot(ledger.routes["provider-a"], ledger.routes["provider-b"])
                if daily:
                    self.assertTrue(ledger.routes["provider-a"].quarantined)
                else:
                    self.assertGreater(ledger.routes["provider-a"].cooldown_until, 0)

    def test_seventy_percent_soft_threshold_deprioritizes_near_limit_route(self):
        routes = {
            "near-limit": self._route("NVIDIA", "strong-model", 3, ("planning",)),
            "healthy": self._route("Groq", "balanced-model", 2, ("planning",)),
        }
        ledger = orchestrator.initialize_quota_ledger(routes)
        ledger.routes["near-limit"].tokens_used = 710
        ledger.routes["healthy"].tokens_used = 200
        ranked = ledger.rank_for_layer("supervisor", work_type="planning", required_capabilities={"tool_calling"})
        self.assertEqual(ranked[0].route_id, "healthy")

    def test_503_cooldown_and_daily_429_quarantine(self):
        ledger = orchestrator.initialize_quota_ledger({
            "transient": self._route("A", "model-a"),
            "daily": self._route("B", "model-b"),
        })
        ledger.record_call("transient", success=False, error_code="503", cooldown_seconds=30)
        self.assertGreater(ledger.routes["transient"].cooldown_until, 0)
        self.assertFalse(ledger.routes["transient"].is_available())
        ledger.record_call("daily", success=False, error_code="429_DAILY", daily_quota_hit=True)
        self.assertTrue(ledger.routes["daily"].quarantined)
        self.assertFalse(ledger.routes["daily"].is_available())


    def test_native_gemini_is_skipped_when_non_gemini_route_is_current_winner(self):
        routes = {
            "nvidia": self._route("NVIDIA", "nvidia-planner", 3, ("planning",)),
            "gemini": self._route("Gemini", "gemini-planner", 2, ("planning",)),
        }
        orchestrator.initialize_quota_ledger(routes)
        response = object()
        with (
            patch.object(orchestrator, "_generate_with_openai_fallback", return_value=response) as fallback,
        ):
            result = orchestrator.generate_gemini_with_retries(
                object(), model="gemini-planner", contents=[], config={}, stage="test"
            )
        self.assertIs(result, response)
        fallback.assert_called_once()

    def test_report_artifacts_cover_success_partial_blocked_and_exception(self):
        cases = ("COMPLETED", "PARTIAL", "BLOCKED", "FAILED")
        with tempfile.TemporaryDirectory() as directory:
            for state in cases:
                with self.subTest(state=state):
                    orchestrator.TASK_OUTCOMES[:] = [SubtaskOutcome(
                        subtask_id="case", title="Case outcome", layer="worker_team",
                        assigned_route="route", provider="Provider", state=state,
                        blocker_or_error="" if state == "COMPLETED" else "mocked terminal reason",
                    )]
                    orchestrator.RUN_TERMINAL_STATE = state
                    orchestrator.RUN_TERMINAL_ERROR = "mocked exception" if state == "FAILED" else ""
                    md = Path(directory) / f"{state}.md"
                    js = Path(directory) / f"{state}.json"
                    with patch.dict(os.environ, {
                        "AGENT_REPORT_PATH": str(md),
                        "TASK_STATUS_JSON_PATH": str(js),
                        "GITHUB_STEP_SUMMARY": "",
                        "GITHUB_REPOSITORY": "owner/repo",
                        "SUPERVISOR_BRANCH": "feature/test",
                        "TASK_TEXT": "offline status test",
                    }, clear=False):
                        orchestrator._write_terminal_status("owner/repo", "offline status test")
                    payload = json.loads(js.read_text(encoding="utf-8"))
                    self.assertEqual(payload["overall_status"], state)
                    self.assertIn(state, md.read_text(encoding="utf-8"))
                    self.assertEqual(payload["subtasks"][0]["state"], state)


class Phase16SimpleToolFocusTests(unittest.TestCase):
    def test_simple_supervisor_exposes_only_the_strict_allowlist(self):
        names = {
            item["name"] for item in orchestrator._supervisor_tool_declarations("simple")
        }
        self.assertEqual(
            names,
            {"write_repository_file", "read_repository_file", "delegate_specialist"},
        )

    def test_medium_and_complex_keep_the_full_supervisor_toolset(self):
        full_names = {
            item["name"] for item in [*TOOL_DECLARATIONS, orchestrator.DELEGATE_DECLARATION]
        }
        for complexity in ("medium", "complex"):
            with self.subTest(complexity=complexity):
                self.assertEqual(
                    {item["name"] for item in orchestrator._supervisor_tool_declarations(complexity)},
                    full_names,
                )

    def test_workflow_generates_and_uploads_model_health_dashboard(self):
        workflow_path = (
            Path(__file__).resolve().parents[2]
            / ".github" / "workflows" / "ai-team-orchestrator.yml"
        )
        workflow = workflow_path.read_text(encoding="utf-8")
        self.assertIn("render_model_dashboard.py", workflow)
        self.assertIn("provider_health_cache.json", workflow)
        upload_section = workflow.split(
            "- name: Upload TASK_STATUS_REPORT.md and task_status.json", 1
        )[1]
        self.assertIn("MODEL_HEALTH_DASHBOARD.md", upload_section)


class Phase17FinalSimplePolishTests(unittest.TestCase):
    def test_write_repository_file_defaults_missing_or_blank_commit_message(self):
        for supplied in (None, "", "   "):
            with self.subTest(message=supplied):
                arguments = {"path": "docs/quick-note.md", "branch": "task/phase17", "content": "sample"}
                if supplied is not None:
                    arguments["message"] = supplied
                prepared = orchestrator._prepare_supervisor_tool_arguments(
                    "write_repository_file", arguments
                )
                broker = Mock()
                broker.execute("write_repository_file", prepared)
                broker.execute.assert_called_once_with(
                    "write_repository_file",
                    {
                        "path": "docs/quick-note.md",
                        "branch": "task/phase17",
                        "content": "sample",
                        "message": "chore: update docs/quick-note.md",
                    },
                )
                self.assertNotIn("message", arguments) if supplied is None else None

    def test_simple_supervisor_does_not_expose_repository_or_ci_browsing_tools(self):
        names = {
            item["name"] for item in orchestrator._supervisor_tool_declarations("simple")
        }
        forbidden = {
            "list_check_runs", "list_workflow_runs", "list_repository_files",
            "list_workflows", "list_branches", "list_pull_requests",
            "read_repository_settings", "read_branch_protection", "repository_overview",
        }
        self.assertTrue(forbidden.isdisjoint(names))

    def test_simple_cap_is_12_and_medium_complex_remain_45(self):
        self.assertEqual(orchestrator._supervisor_tool_call_limit("simple"), 12)
        self.assertEqual(orchestrator._supervisor_tool_call_limit("medium"), 45)
        self.assertEqual(orchestrator._supervisor_tool_call_limit("complex"), 45)

    def test_simple_delegation_limit(self):
        original = orchestrator.CURRENT_TASK_COMPLEXITY
        try:
            orchestrator.CURRENT_TASK_COMPLEXITY = "simple"
            orchestrator._enforce_simple_delegation_limit(0)
            with self.assertRaisesRegex(RuntimeError, "at most one"):
                orchestrator._enforce_simple_delegation_limit(1)
        finally:
            orchestrator.CURRENT_TASK_COMPLEXITY = original

    def test_simple_scope_lock(self):
        original = orchestrator.CURRENT_TASK_COMPLEXITY
        saved = set(orchestrator.SIMPLE_SCOPE_LOCK_PATHS)
        try:
            orchestrator.CURRENT_TASK_COMPLEXITY = "simple"
            orchestrator.SIMPLE_SCOPE_LOCK_PATHS.clear()
            orchestrator._simple_scope_lock_register(["a.py", "b.py", "c.py"])
            with self.assertRaisesRegex(PermissionError, "Re-run.*medium"):
                orchestrator._simple_scope_lock_register(["d.py"])
        finally:
            orchestrator.CURRENT_TASK_COMPLEXITY = original
            orchestrator.SIMPLE_SCOPE_LOCK_PATHS.clear()
            orchestrator.SIMPLE_SCOPE_LOCK_PATHS.update(saved)

    def test_simple_local_verification_zero_llm(self):
        original = orchestrator.CURRENT_TASK_COMPLEXITY
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "demo.py").write_text("value = 1\n", encoding="utf-8")
            (root / "test_demo.py").write_text("import unittest\n", encoding="utf-8")
            calls = []
            def fake_run(command, **kwargs):
                calls.append(command)
                return SimpleNamespace(returncode=0, stdout="OK", stderr="")
            try:
                orchestrator.CURRENT_TASK_COMPLEXITY = "simple"
                with patch.object(orchestrator, "ROOT", root), patch.object(orchestrator.subprocess, "run", side_effect=fake_run), patch.object(orchestrator, "current_head_sha", return_value="testsha"), patch.object(orchestrator, "generate_gemini_with_retries") as llm:
                    result = orchestrator.run_simple_local_verification(["demo.py", "test_demo.py"], tested_sha="testsha")
                self.assertEqual(result["verdict"], "PASS")
                self.assertEqual(result["tested_sha"], "testsha")
                self.assertEqual(len(calls), 3)
                self.assertEqual(llm.call_count, 0)
            finally:
                orchestrator.CURRENT_TASK_COMPLEXITY = original

class Phase21SimplePythonPathTests(unittest.TestCase):
    def test_simple_runner_supports_package_qualified_import_and_preserves_pythonpath(self):
        original = orchestrator.CURRENT_TASK_COMPLEXITY
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo = root / "demo"
            demo.mkdir()
            existing = root / "existing-pythonpath"
            existing.mkdir()
            (demo / "__init__.py").write_text("", encoding="utf-8")
            (demo / "sample.py").write_text("VALUE = 42\n", encoding="utf-8")
            (demo / "test_sample.py").write_text(
                "import unittest\nfrom demo.sample import VALUE\n"
                "class PackageImportTests(unittest.TestCase):\n"
                "    def test_value(self):\n"
                "        self.assertEqual(VALUE, 42)\n",
                encoding="utf-8",
            )
            try:
                orchestrator.CURRENT_TASK_COMPLEXITY = "simple"
                with (
                    patch.object(orchestrator, "ROOT", root),
                    patch.object(orchestrator, "current_head_sha", return_value="phase21-test-sha"),
                    patch.dict(os.environ, {"PYTHONPATH": str(existing)}, clear=False),
                    patch.object(orchestrator, "generate_gemini_with_retries") as llm,
                ):
                    result = orchestrator.run_simple_local_verification(
                        ["demo/sample.py", "demo/test_sample.py"],
                        tested_sha="phase21-test-sha",
                    )
                self.assertEqual(result["verdict"], "PASS", result["output"])
                self.assertIn(str(root), result["output"])
                self.assertIn(str(demo), result["output"])
                self.assertIn(str(existing), result["output"])
                self.assertIn("Ran 1 test", result["output"])
                self.assertEqual(llm.call_count, 0)
            finally:
                orchestrator.CURRENT_TASK_COMPLEXITY = original

class Phase22GitAuthorIdentityTests(unittest.TestCase):
    def test_staged_specialist_commit_succeeds_without_global_git_author_config(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "home"
            home.mkdir()
            global_config = root / "missing-global-gitconfig"
            environment = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(home),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": str(global_config),
            }
            subprocess.run(
                ["git", "init"], cwd=root, env=environment,
                capture_output=True, text=True, check=True,
            )
            staged_file = root / "specialist-change.txt"
            staged_file.write_text("offline staged specialist change", encoding="utf-8")
            subprocess.run(
                ["git", "add", "specialist-change.txt"], cwd=root, env=environment,
                capture_output=True, text=True, check=True,
            )
            with patch.object(orchestrator, "ROOT", root):
                self.assertTrue(
                    orchestrator._commit_staged_changes("phase22-offline", env=environment)
                )
            author = subprocess.run(
                ["git", "log", "-1", "--format=%an <%ae>"],
                cwd=root, env=environment, capture_output=True, text=True, check=True,
            ).stdout.strip()
            self.assertEqual(
                author,
                "ai-team-supervisor[bot] <ai-team-supervisor[bot]@users.noreply.github.com>",
            )
            self.assertFalse(global_config.exists())


class TargetRepositoryPassthroughTests(unittest.TestCase):
    def test_explicit_target_repo_wins_over_workflow_host_repository(self):
        with patch.dict(os.environ, {
            "TARGET_REPO": "owner/external-repo",
            "GITHUB_REPOSITORY": "tomycumber-dotcom/ai-team",
        }, clear=True):
            self.assertEqual(orchestrator._target_repository(), "owner/external-repo")

    def test_empty_target_repo_falls_back_to_workflow_host_repository(self):
        with patch.dict(os.environ, {
            "TARGET_REPO": "",
            "GITHUB_REPOSITORY": "tomycumber-dotcom/ai-team",
        }, clear=True):
            self.assertEqual(orchestrator._target_repository(), "tomycumber-dotcom/ai-team")

    def test_workflow_passes_target_repo_without_overwriting_reserved_github_repository(self):
        workflow = (
            Path(__file__).resolve().parents[2]
            / ".github" / "workflows" / "ai-team-orchestrator.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("TARGET_REPO: ${{ env.TARGET_REPO }}", workflow)
        self.assertNotIn("GITHUB_REPOSITORY: ${{ env.TARGET_REPO }}", workflow)

class TaskBranchFetchFailureTests(unittest.TestCase):
    def test_sync_task_branch_skips_when_remote_ref_missing(self):
        control_plane = SimpleNamespace(supervisor_token="<TOK>")
        fetch_error = subprocess.CalledProcessError(
            128,
            ["git", "fetch", "origin", "ai-team/run-1-1"],
            stderr="fatal: couldn't find remote ref ai-team/run-1-1",
        )
        with (
            patch.object(orchestrator, "ROOT", Path("/offline-test-repo")),
            patch.dict(os.environ, {"SUPERVISOR_BRANCH": "ai-team/run-1-1"}, clear=False),
            patch.object(
                orchestrator.subprocess,
                "run",
                side_effect=[SimpleNamespace(stdout="", stderr=""), fetch_error],
            ) as run,
        ):
            orchestrator.synchronize_task_branch(control_plane, "agent-1")

        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[1].args[0], [
            "git", "fetch", "origin", "ai-team/run-1-1"
        ])
        self.assertFalse(any(
            call.args and isinstance(call.args[0], list) and "rebase" in call.args[0]
            for call in run.call_args_list
        ))

    def test_sync_task_branch_surfaces_redacted_fetch_error(self):
        control_plane = SimpleNamespace(supervisor_token="<TOK>")
        fetch_error = subprocess.CalledProcessError(
            128,
            ["git", "fetch", "origin", "ai-team/run-1-1"],
            stderr=(
                "fatal: repository error token=<TOK> auth=<AUTH> "
                "AUTHORIZATION: basic <HDR>"
            ),
        )
        with (
            patch.object(orchestrator, "ROOT", Path("/offline-test-repo")),
            patch.dict(os.environ, {"SUPERVISOR_BRANCH": "ai-team/run-1-1"}, clear=False),
            patch.object(
                orchestrator.subprocess,
                "run",
                side_effect=[SimpleNamespace(stdout="", stderr=""), fetch_error],
            ) as run,
        ):
            with self.assertRaises(RuntimeError) as raised:
                orchestrator.synchronize_task_branch(control_plane, "agent-1")

        message = str(raised.exception)
        self.assertIn("Task branch fetch failed:", message)
        self.assertIn("repository error", message)
        for secret_marker in ("<TOK>", "<AUTH>", "<HDR>"):
            self.assertNotIn(secret_marker, message)
        self.assertEqual(run.call_count, 2)
        self.assertFalse(any(
            call.args and isinstance(call.args[0], list) and "rebase" in call.args[0]
            for call in run.call_args_list
        ))


class DelegationStringListCoercionTests(unittest.TestCase):
    def test_none_empty_json_comma_separated_and_list_values(self):
        for field in ("capabilities", "fallback_routes", "target_files", "depends_on"):
            with self.subTest(field=field):
                coerce = lambda value: orchestrator._coerce_string_list(value, field)
                self.assertEqual(coerce(None), [])
                self.assertEqual(coerce(""), [])
                self.assertEqual(coerce("   "), [])
                self.assertEqual(coerce('["one", "two"]'), ["one", "two"])
                self.assertEqual(coerce(" one, two ,three "), ["one", "two", "three"])
                self.assertEqual(coerce([" one ", "two"]), ["one", "two"])

    def test_invalid_types_and_non_string_items_are_rejected_for_each_field(self):
        for field in ("capabilities", "fallback_routes", "target_files", "depends_on"):
            for value in ({"bad": "value"}, 7, True, ["valid", 3], [""]):
                with self.subTest(field=field, value=value):
                    with self.assertRaisesRegex(ValueError, field + " must be a list of non-empty strings"):
                        orchestrator._coerce_string_list(value, field)

    def test_plan_string_list_fields_accept_json_and_comma_separated_strings(self):
        payload = {
            "objective": "Normalize delegation inputs",
            "task_type": "implementation",
            "implementation_plan": '["Step one", "Step two"]',
            "acceptance_criteria": "Tests pass,No malformed types accepted",
            "likely_files": "scripts/agent/supervisor_orchestrator.py",
            "delegation": None,
            "risks_and_gates": "No direct main writes",
        }
        normalized = json.loads(orchestrator.validate_plan(json.dumps(payload), "test"))
        self.assertEqual(normalized["implementation_plan"], ["Step one", "Step two"])
        self.assertEqual(normalized["acceptance_criteria"], ["Tests pass", "No malformed types accepted"])
        self.assertEqual(normalized["likely_files"], ["scripts/agent/supervisor_orchestrator.py"])
        self.assertEqual(normalized["delegation"], [])
        self.assertEqual(normalized["risks_and_gates"], ["No direct main writes"])


class DeprecatedCloudflareRouteTests(unittest.TestCase):
    def test_deprecated_cloudflare_models_are_not_registered(self):
        deprecated = {
            "@cf/deepseek-ai/deepseek-v4-pro-0813",
            "@cf/moonshotai/kimi-k2.7-code",
        }
        with patch.dict(os.environ, {
            "CLOUDFLARE_AI_API_KEY": "offline-test-key",
            "CLOUDFLARE_AI_BASE_URL": "https://api.cloudflare.com/client/v4/accounts/test/ai/v1",
            "CLOUDFLARE_AI_MODELS": ",".join(sorted(deprecated | {"@cf/meta/llama-3.3-70b-instruct"})),
        }, clear=True):
            routes = config.configured_model_routes()
        registered_models = {route.model for route in routes.values()}
        self.assertTrue(deprecated.isdisjoint(registered_models))
        self.assertIn("@cf/meta/llama-3.3-70b-instruct", registered_models)

    def test_deprecated_cloudflare_models_are_filtered_from_custom_registry(self):
        deprecated = {
            "@cf/deepseek-ai/deepseek-v4-pro-0813",
            "@cf/moonshotai/kimi-k2.7-code",
        }
        records = {
            f"custom:{index}": {
                "provider": "Cloudflare_AI",
                "base_url": "https://api.cloudflare.com/client/v4/accounts/test/ai/v1",
                "model": model,
                "secret_name": "CLOUDFLARE_AI_API_KEY",
            }
            for index, model in enumerate(deprecated)
        }
        with patch.dict(os.environ, {"MODEL_ROUTES_JSON": json.dumps(records)}, clear=True):
            routes = config.configured_model_routes()
        self.assertTrue(deprecated.isdisjoint(route.model for route in routes.values()))


class Run88To91OrchestrationHardeningTests(unittest.TestCase):
    def test_delegated_worker_prompt_preserves_original_literal_requirements(self):
        original = (
            'Create schema with "status": {"enum": ["draft", "active"]}, '
            '"owner_id": {"type": "string"}, and files ["a.json", "b.json"].'
        )
        prompt = orchestrator.build_delegated_worker_task(
            "Implement the requested schemas.", original
        )
        self.assertIn("Implement the requested schemas.", prompt)
        self.assertIn(original, prompt)
        self.assertIn('"status": {"enum": ["draft", "active"]}', prompt)
        self.assertLessEqual(len(prompt), 24000)

    def test_repository_changed_files_uses_base_diff_and_untracked_status(self):
        base_sha = "a" * 40
        results = [
            SimpleNamespace(stdout="packages/contracts/schema.json\n", stderr=""),
            SimpleNamespace(stdout="?? packages/contracts/new-schema.json\n", stderr=""),
        ]
        with (
            patch.object(orchestrator, "ROOT", Path("/offline-repo")),
            patch.object(orchestrator.subprocess, "run", side_effect=results) as run,
        ):
            changed = orchestrator.repository_changed_files(base_sha)
        self.assertEqual(changed, [
            "packages/contracts/new-schema.json",
            "packages/contracts/schema.json",
        ])
        self.assertIn(base_sha + "...HEAD", run.call_args_list[0].args[0])

    def test_complex_supervisor_keeps_tier_two_after_tier_three(self):
        tier3 = SimpleNamespace(route_id="tier3-route", quality_tier=3)
        tier2 = SimpleNamespace(route_id="tier2-route", quality_tier=2)
        ledger = SimpleNamespace(rank_for_layer=Mock(return_value=[tier3, tier2]))
        with (
            patch.object(orchestrator, "QUOTA_LEDGER", ledger),
            patch.object(orchestrator, "CURRENT_TASK_COMPLEXITY", "complex"),
        ):
            ranked = orchestrator._rank_routes_for_task(
                "supervisor", work_type="planning", required_capabilities={"tool_calling"}
            )
        self.assertEqual([item.route_id for item in ranked], ["tier3-route", "tier2-route"])

    def test_delegated_worker_write_guard_stops_repeated_supervisor_rewrite(self):
        original = list(orchestrator.TASK_OUTCOMES)
        try:
            orchestrator.TASK_OUTCOMES[:] = [SubtaskOutcome(
                subtask_id="worker-schema",
                title="Schema implementation",
                layer="worker_team",
                assigned_route="worker-route",
                provider="provider",
                state="COMPLETED",
                files_changed=["packages/contracts/schema.json"],
            )]
            attempts = {}
            first, stop_first = orchestrator._guard_supervisor_write_after_worker(
                "packages/contracts/schema.json", attempts
            )
            second, stop_second = orchestrator._guard_supervisor_write_after_worker(
                "packages/contracts/schema.json", attempts
            )
            self.assertIn("already changed by a delegated worker", first["error"])
            self.assertFalse(stop_first)
            self.assertIn("already changed by a delegated worker", second["error"])
            self.assertTrue(stop_second)
            self.assertEqual(attempts["packages/contracts/schema.json"], 2)
        finally:
            orchestrator.TASK_OUTCOMES[:] = original



    def test_terminal_report_preserves_actual_changes_as_partial_and_marks_draft_publication(self):
        previous_state = orchestrator.RUN_TERMINAL_STATE
        previous_error = orchestrator.RUN_TERMINAL_ERROR
        previous_outcomes = list(orchestrator.TASK_OUTCOMES)
        try:
            orchestrator.TASK_OUTCOMES.clear()
            orchestrator.RUN_TERMINAL_STATE = "PARTIAL"
            orchestrator.RUN_TERMINAL_ERROR = "RuntimeError: supervisor routes exhausted"
            with tempfile.TemporaryDirectory() as directory:
                md = Path(directory) / "TASK_STATUS_REPORT.md"
                js = Path(directory) / "task_status.json"
                with (
                    patch.dict(os.environ, {
                        "AGENT_REPORT_PATH": str(md),
                        "TASK_STATUS_JSON_PATH": str(js),
                        "GITHUB_STEP_SUMMARY": "",
                        "GITHUB_REPOSITORY": "owner/repo",
                        "SUPERVISOR_BRANCH": "feature/partial",
                        "TASK_TEXT": "preserve partial output",
                        "AI_TEAM_CACHE_DIR": str(Path(directory) / "cache"),
                    }, clear=False),
                    patch.object(orchestrator, "repository_changed_files", return_value=["packages/contracts/schema.json"]),
                    patch.object(orchestrator, "_record_file_shas", return_value={"packages/contracts/schema.json": "a" * 40}),
                    patch.object(orchestrator, "render_dashboard"),
                ):
                    orchestrator._write_terminal_status("owner/repo", "preserve partial output")
                payload = json.loads(js.read_text(encoding="utf-8"))
                markdown = md.read_text(encoding="utf-8")
                self.assertEqual(payload["files_changed"], ["packages/contracts/schema.json"])
                partial = next(item for item in payload["subtasks"] if item["subtask_id"] == "supervisor-control-loop")
                self.assertEqual(partial["state"], "PARTIAL")
                self.assertIn("packages/contracts/schema.json", markdown)
                self.assertIn("post-orchestrator workflow step", markdown)
        finally:
            orchestrator.RUN_TERMINAL_STATE = previous_state
            orchestrator.RUN_TERMINAL_ERROR = previous_error
            orchestrator.TASK_OUTCOMES[:] = previous_outcomes



class Run92OrchestrationHardeningTests(unittest.TestCase):
    def setUp(self):
        orchestrator.reset_provider_usage()
        orchestrator.RUN_FAILED_ROUTE_IDS.clear()
        orchestrator.TASK_OUTCOMES.clear()
        orchestrator.ORCHESTRATION_AUDIT.clear()
        orchestrator.QUOTA_LEDGER = None
        orchestrator.QUOTA_ROUTE_CATALOG.clear()
        self.previous_complexity = orchestrator.CURRENT_TASK_COMPLEXITY

    def tearDown(self):
        orchestrator.CURRENT_TASK_COMPLEXITY = self.previous_complexity
        orchestrator.RUN_FAILED_ROUTE_IDS.clear()

    def test_transient_route_failure_opens_run_scoped_circuit(self):
        route = replace(
            orchestrator.ROUTES["planner"],
            provider="groq",
            model="openai/gpt-oss-120b",
            quality_tier=2,
            capabilities=("planning", "reasoning", "tool_calling"),
            task_types=("planning",),
        )
        orchestrator.initialize_quota_ledger({"groq-route": route})
        orchestrator.CURRENT_TASK_COMPLEXITY = "medium"
        orchestrator._record_route_result(
            "groq-route", success=False,
            error=RuntimeError("HTTP 429 rate_limit_exceeded TPM Limit 8000"),
        )
        self.assertIn("groq-route", orchestrator.RUN_FAILED_ROUTE_IDS)
        self.assertNotIn(
            "groq-route",
            [state.route_id for state in orchestrator._rank_routes_for_task(
                "supervisor", work_type="planning", required_capabilities={"tool_calling"}
            )],
        )
        self.assertTrue(any(event.get("event") == "run_route_circuit_open" for event in orchestrator.ORCHESTRATION_AUDIT))

    def test_small_provider_input_budget_skips_oversized_request(self):
        route = SimpleNamespace(provider="clod", context_window=32000)
        oversized = [{"role": "user", "content": "x" * 24000}]
        fits, estimate, cap = orchestrator.route_request_fits(
            route, oversized, max_output_tokens=0
        )
        self.assertEqual(cap, 8000)
        self.assertGreater(estimate, 6400)
        self.assertFalse(fits)
        small = [{"role": "user", "content": "short request"}]
        self.assertTrue(orchestrator.route_request_fits(route, small, max_output_tokens=0)[0])

    def test_rollback_refuses_when_local_head_disagrees_with_failed_sha(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                            "commit", "--allow-empty", "-m", "base"], cwd=root, check=True, capture_output=True)
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True,
                                  capture_output=True, text=True).stdout.strip()
            other = "f" * 40 if head != "f" * 40 else "e" * 40
            with (
                patch.object(orchestrator, "ROOT", root),
                patch.dict(os.environ, {"SUPERVISOR_BRANCH": "ai-team/test"}, clear=False),
            ):
                with self.assertRaisesRegex(RuntimeError, "does not match reconciled failed SHA"):
                    orchestrator.rollback_failed_specialist_attempt(
                        SimpleNamespace(supervisor_token="test-token"), "worker", head, other
                    )

    def test_rollback_refusal_names_exact_dirty_untracked_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                            "commit", "--allow-empty", "-m", "base"], cwd=root, check=True, capture_output=True)
            (root / "untracked-fragment.json").write_text("{}", encoding="utf-8")
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True,
                                  capture_output=True, text=True).stdout.strip()
            with (
                patch.object(orchestrator, "ROOT", root),
                patch.dict(os.environ, {"SUPERVISOR_BRANCH": "ai-team/test"}, clear=False),
            ):
                with self.assertRaisesRegex(RuntimeError, "untracked-fragment.json"):
                    orchestrator.rollback_failed_specialist_attempt(
                        SimpleNamespace(supervisor_token="test-token"), "worker", head, head
                    )

    def test_worker_and_layer2_receive_reconciled_head_sha(self):
        source = inspect.getsource(orchestrator.run_delegated_specialist)
        self.assertIn('attempt_env["SUPERVISOR_HEAD_SHA"] = before_agent_sha', source)
        self.assertIn('"head_sha": before_agent_sha', source)
        sync_source = inspect.getsource(orchestrator.synchronize_task_branch)
        self.assertIn('"head_sha": synchronized_sha', sync_source)

    def test_partial_terminal_status_separates_verified_and_reported_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            md_path = root / "status.md"
            json_path = root / "task_status.json"
            orchestrator.RUN_BASE_SHA = "a" * 40
            orchestrator.RUN_TASK_FINGERPRINT = "fingerprint"
            orchestrator.RUN_TERMINAL_STATE = "PARTIAL"
            orchestrator.RUN_TERMINAL_ERROR = "specialist stopped after partial work"
            orchestrator.TASK_OUTCOMES.append(SubtaskOutcome(
                subtask_id="worker-1", title="worker", layer="worker_team",
                assigned_route="route-a", provider="provider-a", state="PARTIAL",
                files_changed=["verified.py", "reported-only.py"],
            ))
            with (
                patch.object(orchestrator, "repository_changed_files", return_value=["verified.py"]),
                patch.object(orchestrator, "render_dashboard"),
                patch.dict(os.environ, {
                    "TASK_STATUS_JSON_PATH": str(json_path),
                    "AGENT_REPORT_PATH": str(md_path),
                    "AI_TEAM_CACHE_DIR": str(root / "cache"),
                    "SUPERVISOR_BRANCH": "ai-team/test",
                }, clear=False),
            ):
                orchestrator._write_terminal_status("owner/repo", "test task")
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["files_changed"], ["verified.py"])
            self.assertEqual(payload["verified_repo_diff_files"], ["verified.py"])
            self.assertEqual(payload["reported_subtask_files"], ["reported-only.py", "verified.py"])
            self.assertEqual(payload["unverified_or_not_in_diff_reported_files"], ["reported-only.py"])


    def test_synthetic_token_budget_does_not_quarantine_healthy_routes(self):
        route = RouteQuotaState(
            route_id="env:test:healthy", provider="test", model="healthy",
            token_budget=60_000, request_budget=20, capabilities=("tool_calling",),
        )
        ledger = ProviderQuotaLedger([route])
        ledger.record_result(route.route_id, tokens_used=48_000, success=True)
        self.assertTrue(route.is_available())
        self.assertTrue(ledger.can_start_request(route.route_id, estimated_tokens=20_000))
        self.assertFalse(route.quarantined)
        self.assertEqual(route.quarantine_reason, "")

    def test_fallback_keeps_unused_healthy_routes_even_if_provider_was_previously_failed(self):
        route = replace(
            orchestrator.ROUTES["planner"], provider="previously-failed-provider",
            quality_tier=3, capabilities=("planning", "reasoning", "tool_calling"),
        )
        state = RouteQuotaState(
            route_id="env:unused:route", provider=route.provider, model=route.model,
            capabilities=route.capabilities, quality_tier=3,
        )
        ledger = ProviderQuotaLedger([state])
        orchestrator.SUPERVISOR_FAILED_PROVIDERS.add(route.provider.casefold())
        with (
            patch.object(orchestrator, "QUOTA_LEDGER", ledger),
            patch.object(orchestrator, "QUOTA_ROUTE_CATALOG", {state.route_id: route}),
            patch.object(orchestrator, "_rank_routes_for_task", return_value=[state]),
            patch.object(orchestrator, "_preflighted_route_ids", return_value=set()),
        ):
            selected = orchestrator._fallback_supervisor_routes(include_lazy=True)
        self.assertEqual([item[0] for item in selected], [state.route_id])
        orchestrator.SUPERVISOR_FAILED_PROVIDERS.clear()

    def test_control_loop_runtime_error_includes_skip_reasons(self):
        route = replace(orchestrator.ROUTES["planner"], provider="skip-provider")
        state = RouteQuotaState(
            route_id="env:skip:route", provider="skip-provider", model=route.model,
            capabilities=("tool_calling",), token_budget=60_000,
        )
        ledger = ProviderQuotaLedger([state])
        state.quarantined = True
        state.quarantine_reason = "provider disabled"
        with (
            patch.object(orchestrator, "QUOTA_LEDGER", ledger),
            patch.object(orchestrator, "QUOTA_ROUTE_CATALOG", {state.route_id: route}),
            patch.object(orchestrator, "_fallback_supervisor_routes", return_value=[(state.route_id, route)]),
            patch.object(orchestrator, "_preflighted_route_ids", return_value={state.route_id}),
        ):
            with self.assertRaisesRegex(RuntimeError, "quarantined"):
                orchestrator._generate_with_openai_fallback(
                    [{"role": "user", "content": "test"}], {}, "supervisor control loop"
                )

    def test_terminal_status_includes_direct_supervisor_writes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            md_path, json_path = root / "status.md", root / "task_status.json"
            orchestrator.RUN_BASE_SHA = "a" * 40
            orchestrator.RUN_TASK_FINGERPRINT = "fingerprint"
            orchestrator.RUN_TERMINAL_STATE = "PARTIAL"
            orchestrator.RUN_TERMINAL_ERROR = ""
            orchestrator.SUPERVISOR_DIRECT_WRITE_PATHS.clear()
            orchestrator.SUPERVISOR_DIRECT_WRITE_PATHS.add("docs/direct.md")
            with (
                patch.object(orchestrator, "repository_changed_files", return_value=[]),
                patch.object(orchestrator, "render_dashboard"),
                patch.dict(os.environ, {
                    "TASK_STATUS_JSON_PATH": str(json_path),
                    "AGENT_REPORT_PATH": str(md_path),
                    "AI_TEAM_CACHE_DIR": str(root / "cache"),
                    "SUPERVISOR_BRANCH": "ai-team/test",
                }, clear=False),
            ):
                orchestrator._write_terminal_status("owner/repo", "test task")
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["files_changed"], ["docs/direct.md"])
            self.assertEqual(payload["verified_repo_diff_files"], [])
            self.assertEqual(payload["supervisor_direct_write_files"], ["docs/direct.md"])
            orchestrator.SUPERVISOR_DIRECT_WRITE_PATHS.clear()
