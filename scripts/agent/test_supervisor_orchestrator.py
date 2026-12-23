"""Tests that Gemini Helium remains the sole central supervisor."""
from __future__ import annotations

import unittest
from unittest.mock import patch

import supervisor_orchestrator as orchestrator
from google.genai import types
from github_tools import TOOL_DECLARATIONS


class SupervisorAuthorityTests(unittest.TestCase):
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

    def test_gemini_helium_success_is_accepted(self):
        with patch.object(orchestrator, "build_plan_with_gemini", return_value='{"objective":"ok"}') as gemini:
            result = orchestrator.build_plan("Inspect the repository.")
        self.assertEqual(result, '{"objective":"ok"}')
        gemini.assert_called_once()

    def test_transient_gemini_outage_retries_without_promoting_another_model(self):
        with (
            patch.object(
                orchestrator,
                "build_plan_with_gemini",
                side_effect=RuntimeError("503 UNAVAILABLE"),
            ) as gemini,
            patch.object(orchestrator.time, "sleep") as sleep,
        ):
            with self.assertRaisesRegex(RuntimeError, "will not transfer its authority"):
                orchestrator.build_plan("Inspect the repository.")
        self.assertEqual(gemini.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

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
        self.assertEqual(
            delegate["properties"]["work_type"]["enum"],
            ["implementation", "review", "testing", "inspection", "operations", "release"],
        )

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

    def test_transient_error_classifier(self):
        self.assertFalse(orchestrator.is_transient_provider_error(RuntimeError("invalid API key")))
        self.assertTrue(orchestrator.is_transient_provider_error(RuntimeError("503 UNAVAILABLE")))
        self.assertTrue(orchestrator.is_transient_provider_error(RuntimeError("429 RESOURCE_EXHAUSTED")))


if __name__ == "__main__":
    unittest.main()
