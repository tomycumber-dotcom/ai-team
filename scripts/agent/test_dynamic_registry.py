"""Regression tests for dynamic model discovery and provider credential resolution."""
from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from config import (
    ModelRoute,
    available_executable_model_routes,
    available_model_routes,
    configured_model_routes,
    discover_openrouter_free_routes,
    provider_secret_value,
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


if __name__ == "__main__":
    unittest.main()
