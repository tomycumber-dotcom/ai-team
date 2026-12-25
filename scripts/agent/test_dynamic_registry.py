"""Regression tests for dynamic model discovery and provider credential resolution."""
from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from config import (
    ModelRoute,
    _model_class,
    _split_model_list,
    available_executable_model_routes,
    available_model_routes,
    configured_model_routes,
    discover_openrouter_free_routes,
    provider_secret_value,
    rank_model_routes,
    route_supports_work_type,
    validate_task_length,
)


class _FakeResponse:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")


class DynamicModelRegistryTests(unittest.TestCase):
    def test_custom_openai_compatible_route_is_loaded(self) -> None:
        registry = {
            "custom-coder": {
                "provider": "Custom Provider",
                "base_url": "https://models.example/v1",
                "model": "coder-v2",
                "secret_name": "CUSTOM_PROVIDER_API_KEY",
                "role": "Code specialist",
            }
        }
        with patch.dict(os.environ, {"MODEL_ROUTES_JSON": json.dumps(registry)}, clear=False):
            routes = configured_model_routes()
        self.assertIn("custom-coder", routes)
        self.assertEqual(routes["custom-coder"].provider, "Custom Provider")
        self.assertEqual(routes["custom-coder"].model, "coder-v2")

    def test_repository_provider_variables_build_dynamic_routes(self) -> None:
        values = {
            "GEMINI_BASE_URL": "https://gemini.example/v1",
            "GEMINI_MODELS": "gemini-a, gemini-b",
            "NVIDIA_BASE_URL": "https://nvidia.example/v1/systemone",
            "NVIDIA_MODELS": "model-x\nmodel-y",
            "OPENROUTER_BASE_URL": "https://openrouter.example/v1",
            "OPENROUTER_MODELS": "vendor/free-a:free,vendor/free-b:free",
            "XKIRO_BASE_URL": "https://xkiro.example/v1",
            "XKIRO_QWEN3_CODE_PLUS": "qwen/coder-plus:free",
        }
        with patch.dict(os.environ, values, clear=True):
            routes = configured_model_routes()
        expected = {
            "env:gemini:gemini-a", "env:gemini:gemini-b",
            "env:nvidia:model-x", "env:nvidia:model-y",
            "env:openrouter:vendor/free-a:free", "env:openrouter:vendor/free-b:free",
            "env:xkiro:qwen/coder-plus:free",
        }
        self.assertTrue(expected.issubset(routes))
        self.assertEqual(routes["env:nvidia:model-x"].base_url, "https://nvidia.example/v1/systemone")
        self.assertEqual(routes["env:gemini:gemini-a"].secret_name, "GEMINI_API_KEY")
        self.assertNotIn("planner", routes)
        self.assertNotIn("coder", routes)

    def test_provider_model_list_is_authoritative_and_supports_future_updates(self) -> None:
        with patch.dict(os.environ, {
            "GEMINI_BASE_URL": "https://gemini.example/v1",
            "GEMINI_MODELS": "new-model-a,new-model-b",
        }, clear=True):
            first = configured_model_routes()
        self.assertIn("env:gemini:new-model-a", first)
        self.assertNotIn("env:gemini:new-model-c", first)
        with patch.dict(os.environ, {
            "GEMINI_BASE_URL": "https://gemini.example/v1",
            "GEMINI_MODELS": "new-model-c",
        }, clear=True):
            second = configured_model_routes()
        self.assertIn("env:gemini:new-model-c", second)
        self.assertNotIn("env:gemini:new-model-a", second)

    def test_openrouter_models_accept_existing_mixed_case_variable_name(self) -> None:
        with patch.dict(os.environ, {
            "OPENROUTER_BASE_URL": "https://openrouter.example/v1",
            "OPENROUTER_MODELS": "vendor/model:free",
        }, clear=True):
            route = configured_model_routes()["env:openrouter:vendor/model:free"]
        self.assertEqual(route.model, "vendor/model:free")

    def test_openrouter_models_ignore_misspelled_legacy_variable(self) -> None:
        values = {
            "OPENROUTER_BASE_URL": "https://openrouter.example/v1",
            "OPENROUTER_MODELS": "vendor/canonical:free",
        }
        legacy_variable = "OPENROUTER_MODE" + "lS"
        values[legacy_variable] = "vendor/legacy:free"
        with patch.dict(os.environ, values, clear=True):
            routes = configured_model_routes()
        self.assertIn("env:openrouter:vendor/canonical:free", routes)
        self.assertNotIn("env:openrouter:vendor/legacy:free", routes)

    def test_incomplete_provider_configuration_fails_with_variable_names(self) -> None:
        with patch.dict(os.environ, {"GEMINI_BASE_URL": "https://gemini.example/v1"}, clear=True):
            with self.assertRaisesRegex(ValueError, "GEMINI_BASE_URL and GEMINI_MODELS"):
                configured_model_routes()

    def test_provider_base_url_requires_https(self) -> None:
        with patch.dict(os.environ, {
            "XKIRO_BASE_URL": "http://xkiro.example/v1",
            "XKIRO_QWEN3_CODE_PLUS": "qwen/coder-plus",
        }, clear=True):
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                configured_model_routes()

    def test_provider_secret_can_be_resolved_from_shared_secret_map(self) -> None:
        with patch.dict(
            os.environ,
            {"MODEL_PROVIDER_KEYS_JSON": json.dumps({"CUSTOM_PROVIDER_API_KEY": "private-value"})},
            clear=True,
        ):
            self.assertEqual(provider_secret_value("CUSTOM_PROVIDER_API_KEY"), "private-value")

    def test_custom_route_cannot_reference_supervisor_or_general_secrets(self) -> None:
        registry = {
            "unsafe-route": {
                "provider": "Custom",
                "base_url": "https://models.example/v1",
                "model": "unsafe",
                "secret_name": "SUPERVISOR_APP_PRIVATE_KEY",
            }
        }
        with patch.dict(os.environ, {"MODEL_ROUTES_JSON": json.dumps(registry)}, clear=True):
            with self.assertRaisesRegex(ValueError, "dedicated"):
                configured_model_routes()

    def test_provider_secret_lookup_rejects_non_api_key_names(self) -> None:
        with patch.dict(os.environ, {"SUPERVISOR_APP_PRIVATE_KEY": "private"}, clear=True):
            with self.assertRaisesRegex(ValueError, "dedicated"):
                provider_secret_value("SUPERVISOR_APP_PRIVATE_KEY")

    def test_direct_provider_secret_takes_precedence(self) -> None:
        with patch.dict(
            os.environ,
            {
                "CUSTOM_PROVIDER_API_KEY": "direct-value",
                "MODEL_PROVIDER_KEYS_JSON": json.dumps({"CUSTOM_PROVIDER_API_KEY": "mapped-value"}),
            },
            clear=True,
        ):
            self.assertEqual(provider_secret_value("CUSTOM_PROVIDER_API_KEY"), "direct-value")

    def test_openrouter_discovery_keeps_free_tool_capable_models(self) -> None:
        payload = {
            "data": [
                {
                    "id": "vendor/free-coder:free",
                    "name": "Free Coder",
                    "pricing": {"prompt": "0", "completion": "0"},
                    "supported_parameters": ["tools", "tool_choice"],
                },
                {
                    "id": "vendor/free-chat:free",
                    "name": "Free Chat",
                    "pricing": {"prompt": "0", "completion": "0"},
                    "supported_parameters": ["temperature"],
                },
                {
                    "id": "vendor/paid-coder",
                    "name": "Paid Coder",
                    "pricing": {"prompt": "0.01", "completion": "0.02"},
                    "supported_parameters": ["tools"],
                },
            ]
        }
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            with patch("config.urllib.request.urlopen", return_value=_FakeResponse(payload)):
                routes = discover_openrouter_free_routes()
        self.assertEqual(list(routes), ["openrouter/vendor/free-coder:free"])
        self.assertEqual(routes["openrouter/vendor/free-coder:free"].provider, "OpenRouter")

    def test_task_limit_accepts_inputs_above_legacy_8000_character_cap(self) -> None:
        # The live supervisor previously rejected tasks at 8,000 characters.
        # The current supported contract allows up to MAX_TASK_CHARS (24,000).
        validate_task_length("x" * 8_001)

    def test_task_limit_rejects_inputs_above_configured_maximum(self) -> None:
        with self.assertRaisesRegex(ValueError, "24,000-character limit"):
            validate_task_length("x" * 24_001)

    def test_openrouter_discovery_excludes_free_models_without_explicit_tool_support(self) -> None:
        payload = {
            "data": [
                {
                    "id": "vendor/free-unknown:free",
                    "name": "Free Unknown",
                    "pricing": {"prompt": "0", "completion": "0"},
                },
                {
                    "id": "vendor/free-empty:free",
                    "name": "Free Empty Metadata",
                    "pricing": {"prompt": "0", "completion": "0"},
                    "supported_parameters": [],
                },
                {
                    "id": "vendor/free-tool:free",
                    "name": "Free Tool Model",
                    "pricing": {"prompt": "0", "completion": "0"},
                    "supported_parameters": ["tools"],
                },
            ]
        }
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            with patch("config.urllib.request.urlopen", return_value=_FakeResponse(payload)):
                routes = discover_openrouter_free_routes()
        self.assertEqual(list(routes), ["openrouter/vendor/free-tool:free"])

    def test_executable_registry_excludes_routes_without_available_credentials(self) -> None:
        registry = {
            "custom-ready": {
                "provider": "Custom",
                "base_url": "https://models.example/v1",
                "model": "ready-v1",
                "secret_name": "CUSTOM_READY_API_KEY",
            },
            "custom-missing": {
                "provider": "Custom",
                "base_url": "https://models.example/v1",
                "model": "missing-v1",
                "secret_name": "CUSTOM_MISSING_API_KEY",
            },
        }
        with patch.dict(
            os.environ,
            {
                "MODEL_ROUTES_JSON": json.dumps(registry),
                "CUSTOM_READY_API_KEY": "credential-value",
            },
            clear=True,
        ):
            routes = available_executable_model_routes(discover=False)
        self.assertEqual(set(routes), {"custom-ready"})
        self.assertNotIn("credential-value", repr(routes))

    def test_executable_registry_resolves_credentials_from_shared_secret_map(self) -> None:
        registry = {
            "custom-mapped": {
                "provider": "Custom",
                "base_url": "https://models.example/v1",
                "model": "mapped-v1",
                "secret_name": "CUSTOM_MAPPED_API_KEY",
            }
        }
        with patch.dict(
            os.environ,
            {
                "MODEL_ROUTES_JSON": json.dumps(registry),
                "MODEL_PROVIDER_KEYS_JSON": json.dumps({"CUSTOM_MAPPED_API_KEY": "mapped-secret"}),
            },
            clear=True,
        ):
            routes = available_executable_model_routes(discover=False)
        self.assertIn("custom-mapped", routes)
        self.assertNotIn("mapped-secret", repr(routes))

    def test_live_health_manifest_filters_out_unhealthy_routes(self) -> None:
        registry = {
            "healthy-route": {
                "provider": "Custom", "base_url": "https://models.example/v1",
                "model": "healthy-v1", "secret_name": "HEALTHY_API_KEY",
            },
            "unhealthy-route": {
                "provider": "Custom", "base_url": "https://models.example/v1",
                "model": "unhealthy-v1", "secret_name": "UNHEALTHY_API_KEY",
            },
        }
        with patch.dict(os.environ, {
            "MODEL_ROUTES_JSON": json.dumps(registry),
            "HEALTHY_API_KEY": "healthy-secret",
            "UNHEALTHY_API_KEY": "unhealthy-secret",
            "MODEL_ROUTE_HEALTH_JSON": json.dumps(["healthy-route"]),
        }, clear=True):
            routes = available_executable_model_routes(discover=False)
        self.assertEqual(set(routes), {"healthy-route"})

    def test_invalid_live_health_manifest_fails_closed(self) -> None:
        with patch.dict(os.environ, {"MODEL_ROUTE_HEALTH_JSON": "{bad"}, clear=True):
            with self.assertRaisesRegex(ValueError, "MODEL_ROUTE_HEALTH_JSON"):
                available_executable_model_routes(discover=False)

    def test_available_registry_includes_custom_and_builtin_routes(self) -> None:
        registry = {
            "custom-reviewer": {
                "provider": "Custom",
                "base_url": "https://models.example/v1",
                "model": "review-v1",
                "secret_name": "CUSTOM_API_KEY",
            }
        }
        with patch.dict(os.environ, {"MODEL_ROUTES_JSON": json.dumps(registry)}, clear=False):
            routes = available_model_routes(discover=False)
        self.assertIn("coder", routes)
        self.assertIn("custom-reviewer", routes)
        self.assertIsInstance(routes["custom-reviewer"], ModelRoute)


    def test_custom_route_capabilities_and_task_types_are_loaded(self) -> None:
        registry = {
            "specialist": {
                "provider": "Custom",
                "base_url": "https://models.example/v1",
                "model": "reasoning-coder",
                "secret_name": "SPECIALIST_API_KEY",
                "capabilities": ["coding", "reasoning", "tool_calling"],
                "task_types": ["implementation", "review"],
                "context_window": 128000,
                "supports_tools": True,
            }
        }
        with patch.dict(os.environ, {"MODEL_ROUTES_JSON": json.dumps(registry)}, clear=True):
            route = configured_model_routes()["specialist"]
        self.assertEqual(set(route.capabilities), {"coding", "reasoning", "tool_calling"})
        self.assertEqual(route.task_types, ("implementation", "review"))
        self.assertEqual(route.context_window, 128000)
        self.assertTrue(route.supports_tools)

    def test_environment_routes_receive_conservative_task_profiles(self) -> None:
        environment = {
            "GEMINI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai",
            "GEMINI_MODELS": "gemini-4-hydrogen,gemini-3.5-flash-lite,gemini-helium",
            "NVIDIA_BASE_URL": "https://integrate.api.nvidia.com/v1",
            "NVIDIA_MODELS": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "OPENROUTER_BASE_URL": "https://openrouter.ai/api/v1",
            "OPENROUTER_MODELS": "openrouter/free",
            "XKIRO_BASE_URL": "https://api.xkiro.com/v1",
            "XKIRO_QWEN3_CODE_PLUS": "qwen/qwen3-coder-plus:free",
        }
        with patch.dict(os.environ, environment, clear=True):
            routes = configured_model_routes()
        self.assertTrue(route_supports_work_type(routes["env:gemini:gemini-4-hydrogen"], "review"))
        self.assertTrue(route_supports_work_type(routes["env:gemini:gemini-helium"], "planning"))
        self.assertTrue(route_supports_work_type(routes["env:xkiro:qwen/qwen3-coder-plus:free"], "implementation"))
        self.assertTrue(route_supports_work_type(routes["env:xkiro:qwen/qwen3-coder-plus:free"], "documentation"))
        self.assertTrue(route_supports_work_type(routes["env:xkiro:qwen/qwen3-coder-plus:free"], "testing"))
        self.assertFalse(route_supports_work_type(routes["env:openrouter:openrouter/free"], "implementation"))

    def test_fallback_route_must_support_tools_and_all_task_capabilities(self) -> None:
        implementation = ModelRoute(
            "Coder", "P", "https://x", "coder", "CODER_API_KEY",
            capabilities=("coding", "code_generation", "tool_calling"),
            task_types=("implementation",),
        )
        review_only = ModelRoute(
            "Reviewer", "P", "https://x", "reviewer", "REVIEW_API_KEY",
            capabilities=("code_review", "reasoning", "security_review", "tool_calling"),
            task_types=("review",),
        )
        no_tools = ModelRoute(
            "Chat", "P", "https://x", "chat", "CHAT_API_KEY",
            capabilities=("coding", "code_generation"),
            task_types=("implementation",),
            supports_tools=False,
        )
        self.assertTrue(route_supports_work_type(implementation, "implementation"))
        self.assertFalse(route_supports_work_type(review_only, "implementation"))
        self.assertFalse(route_supports_work_type(no_tools, "implementation"))

    def test_route_ranking_uses_declared_capabilities_and_task_fit(self) -> None:
        routes = {
            "general": ModelRoute("General", "P", "https://x", "general", "A_API_KEY",
                                  capabilities=("tool_calling",)),
            "coder": ModelRoute("Coder", "P", "https://x", "coder", "B_API_KEY",
                                capabilities=("coding", "code_generation", "tool_calling"),
                                task_types=("implementation",)),
            "reviewer": ModelRoute("Reviewer", "P", "https://x", "reviewer", "C_API_KEY",
                                   capabilities=("code_review", "reasoning", "tool_calling"),
                                   task_types=("review",)),
        }
        self.assertEqual(rank_model_routes("implementation", routes)[0][0], "coder")
        self.assertEqual(rank_model_routes("review", routes)[0][0], "reviewer")


    def test_builtin_routes_declare_capabilities_for_dynamic_ranking(self) -> None:
        # Live provider variables must not alter this built-in registry contract test.
        with patch.dict(os.environ, {}, clear=True):
            routes = configured_model_routes()
            for route_id, route in routes.items():
                if route_id in {"planner", "coder", "architect", "code_reviewer", "ux_reviewer", "openrouter/free"}:
                    self.assertIn("tool_calling", route.capabilities, route_id)
            self.assertEqual(rank_model_routes("implementation", routes)[0][0], "coder")
            self.assertEqual(rank_model_routes("planning", routes)[0][0], "planner")
            self.assertEqual(rank_model_routes("security_audit", routes)[0][0], "architect")
            self.assertTrue(route_supports_work_type(routes["coder"], "testing"))

    def test_builtin_route_contract_is_stable_with_live_nvidia_models(self) -> None:
        with patch.dict(os.environ, {
            "NVIDIA_MODELS": "live-nvidia-model-a,live-nvidia-model-b",
            "NVIDIA_API_KEY": "test-only-placeholder",
        }, clear=False):
            self.test_builtin_routes_declare_capabilities_for_dynamic_ranking()

    def test_non_tool_capable_configured_route_is_not_executable(self) -> None:
        registry = {
            "no-tools": {
                "provider": "Custom",
                "base_url": "https://models.example/v1",
                "model": "chat-only",
                "secret_name": "CHAT_ONLY_API_KEY",
                "supports_tools": False,
            }
        }
        with patch.dict(
            os.environ,
            {"MODEL_ROUTES_JSON": json.dumps(registry), "CHAT_ONLY_API_KEY": "available"},
            clear=True,
        ):
            routes = available_executable_model_routes(discover=False)
        self.assertNotIn("no-tools", routes)



    def test_openrouter_route_exposes_tool_and_multimodal_capabilities(self) -> None:
        payload = {
            "data": [{
                "id": "vendor/multimodal:free",
                "name": "Multimodal",
                "pricing": {"prompt": "0", "completion": "0"},
                "supported_parameters": ["tools", "response_format", "reasoning"],
                "context_length": 64000,
                "architecture": {"input_modalities": ["text", "image"]},
            }]
        }
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            with patch("config.urllib.request.urlopen", return_value=_FakeResponse(payload)):
                route = discover_openrouter_free_routes()["openrouter/vendor/multimodal:free"]
        self.assertTrue({"tool_calling", "structured_output", "reasoning", "image_input"}.issubset(route.capabilities))
        self.assertEqual(route.context_window, 64000)



if __name__ == "__main__":
    unittest.main()


class SevenProviderRegistryRegressionTests(unittest.TestCase):
    def test_all_seven_provider_environment_mappings(self):
        providers = {
            "EXPLABS": ("Explabs", "vendor/explabs-coder"),
            "FREEMODELIN": ("FreeModelIn", "vendor/fmi-coder"),
            "GEMINI": ("Gemini", "gemini-4-hydrogen"),
            "GROQ": ("Groq", "llama-70b"),
            "NVIDIA": ("NVIDIA", "nvidia/nemotron-120b"),
            "OPENROUTER": ("OpenRouter", "vendor/model:free"),
            "XKIRO": ("xKiro", "qwen/qwen3-coder-plus"),
        }
        env = {}
        for prefix, (_, model) in providers.items():
            env[f"{prefix}_API_KEY"] = "offline-test-key"
            env[f"{prefix}_BASE_URL"] = "https://example.invalid/v1"
            env[f"{prefix}_MODELS"] = model
        with patch.dict(os.environ, env, clear=True):
            routes = configured_model_routes()
        for prefix, (provider, model) in providers.items():
            route = routes[f"env:{provider.lower()}:{model}"]
            self.assertEqual(route.provider, provider)
            self.assertEqual(route.model, model)
            self.assertEqual(route.secret_name, f"{prefix}_API_KEY")

    def test_xkiro_models_precedes_legacy_fallback(self):
        env = {
            "XKIRO_API_KEY": "offline-test-key",
            "XKIRO_BASE_URL": "https://example.invalid/v1",
            "XKIRO_MODELS": "new-model",
            "XKIRO_QWEN3_CODE_PLUS": "legacy-model",
        }
        with patch.dict(os.environ, env, clear=True):
            routes = configured_model_routes()
        self.assertIn("env:xkiro:new-model", routes)
        self.assertNotIn("env:xkiro:legacy-model", routes)

    def test_duplicate_model_ids_are_deduplicated_in_order(self):
        self.assertEqual(_split_model_list("alpha,beta,alpha;gamma", "MODELS"), ["alpha", "beta", "gamma"])

    def test_non_tool_model_classes_are_excluded(self):
        for model in ("text-embedding-3", "bge-reranker", "whisper-large", "tts-1", "orpheus-voice", "guard-model", "pii-decider"):
            with self.subTest(model=model):
                supports_tools, tags = _model_class(model)
                self.assertFalse(supports_tools)
                self.assertTrue(tags)


class ProviderRouteIdentityRegressionTests(unittest.TestCase):
    def test_same_model_on_different_providers_remains_two_independent_routes(self):
        env = {
            "EXPLABS_API_KEY": "offline-placeholder",
            "EXPLABS_BASE_URL": "https://explabs.example/v1",
            "EXPLABS_MODELS": "claude-haiku-5.5,claude-haiku-5.5",
            "FREEMODELIN_API_KEY": "offline-placeholder",
            "FREEMODELIN_BASE_URL": "https://freemodelin.example/v1",
            "FREEMODELIN_MODELS": "claude-haiku-5.5",
        }
        with patch.dict(os.environ, env, clear=True):
            routes = configured_model_routes()
        self.assertIn("env:explabs:claude-haiku-5.5", routes)
        self.assertIn("env:freemodelin:claude-haiku-5.5", routes)
        self.assertEqual(routes["env:explabs:claude-haiku-5.5"].provider, "Explabs")
        self.assertEqual(routes["env:freemodelin:claude-haiku-5.5"].provider, "FreeModelIn")
        self.assertEqual(
            sum(route.model == "claude-haiku-5.5" for route in routes.values()),
            2,
        )

    def test_same_provider_duplicates_collapse_but_other_provider_is_retained(self):
        env = {
            "OPENROUTER_API_KEY": "offline-placeholder",
            "OPENROUTER_BASE_URL": "https://openrouter.example/v1",
            "OPENROUTER_MODELS": "recursive/flint-v1.1:free,recursive/flint-v1.1:free",
            "XKIRO_API_KEY": "offline-placeholder",
            "XKIRO_BASE_URL": "https://xkiro.example/v1",
            "XKIRO_MODELS": "recursive/flint-v1.1:free",
        }
        with patch.dict(os.environ, env, clear=True):
            routes = configured_model_routes()
        self.assertIn("env:openrouter:recursive/flint-v1.1:free", routes)
        self.assertIn("env:xkiro:recursive/flint-v1.1:free", routes)
        self.assertEqual(
            sum(route.model == "recursive/flint-v1.1:free" for route in routes.values()),
            2,
        )
