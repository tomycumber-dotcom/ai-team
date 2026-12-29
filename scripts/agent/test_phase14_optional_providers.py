"""Offline tests for the five optional Phase 14 provider registrations."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import _environment_provider_routes, _split_model_list


PROVIDERS = {
    "agnes": ("AGNES_API_KEY", "AGNES_BASE_URL", "AGNES_MODELS", "Agnes"),
    "clod": ("CLOD_API_KEY", "CLOD_BASE_URL", "CLOD_MODELS", "Clod"),
    "cloudflare_ai": (
        "CLOUDFLARE_AI_API_KEY",
        "CLOUDFLARE_AI_BASE_URL",
        "CLOUDFLARE_AI_MODELS",
        "Cloudflare_AI",
    ),
    "gonka": ("GONKA_API_KEY", "GONKA_BASE_URL", "GONKA_MODELS", "Gonka"),
    "sambanova": ("SAMBANOVA_API_KEY", "SAMBANOVA_BASE_URL", "SAMBANOVA_MODELS", "SambaNova"),
}


class Phase14OptionalProviderTests(unittest.TestCase):
    def _environment(self, **overrides):
        values = {}
        for key_name, base_name, models_name, _provider in PROVIDERS.values():
            values[key_name] = "offline-test-key"
            values[base_name] = "https://example.invalid/v1"
            values[models_name] = "gpt-oss-120b"
        values.update(overrides)
        return patch.dict(os.environ, values, clear=True)

    def test_each_provider_loads_with_exact_environment_names(self):
        for slug, (key_name, base_name, models_name, provider) in PROVIDERS.items():
            with self.subTest(provider=slug), self._environment():
                routes = _environment_provider_routes()
                route_id = f"env:{slug}:gpt-oss-120b"
                self.assertIn(route_id, routes)
                self.assertEqual(routes[route_id].provider, provider)
                self.assertEqual(routes[route_id].secret_name, key_name)
                self.assertEqual(routes[route_id].base_url, "https://example.invalid/v1")
                self.assertEqual(routes[route_id].model, "gpt-oss-120b")
                self.assertTrue(os.environ.get(base_name))
                self.assertTrue(os.environ.get(models_name))

    def test_each_provider_is_skipped_if_any_required_value_is_missing_or_empty(self):
        for slug, (key_name, base_name, models_name, _provider) in PROVIDERS.items():
            for missing_name in (key_name, base_name, models_name):
                with self.subTest(provider=slug, missing=missing_name):
                    with self._environment(**{missing_name: ""}):
                        routes = _environment_provider_routes()
                        self.assertFalse(any(route_id.startswith(f"env:{slug}:") for route_id in routes))

    def test_identical_model_ids_remain_separate_across_providers(self):
        with self._environment():
            routes = _environment_provider_routes()
            expected = {
                "env:agnes:gpt-oss-120b",
                "env:clod:gpt-oss-120b",
                "env:cloudflare_ai:gpt-oss-120b",
                "env:gonka:gpt-oss-120b",
                "env:sambanova:gpt-oss-120b",
            }
            self.assertTrue(expected.issubset(routes))
            self.assertEqual(len({routes[item].provider for item in expected}), 5)

    def test_duplicate_models_are_deduplicated_only_within_each_provider(self):
        with self._environment(AGNES_MODELS="gpt-oss-120b, gpt-oss-120b, gemma-4-31B-it"):
            routes = _environment_provider_routes()
            agnes_ids = [route_id for route_id in routes if route_id.startswith("env:agnes:")]
            clod_ids = [route_id for route_id in routes if route_id.startswith("env:clod:")]
            self.assertEqual(
                set(agnes_ids),
                {"env:agnes:gpt-oss-120b", "env:agnes:gemma-4-31B-it"},
            )
            self.assertIn("env:clod:gpt-oss-120b", clod_ids)

    def test_model_list_parser_still_strips_invisible_unicode_and_whitespace(self):
        self.assertEqual(
            _split_model_list("  gpt-oss-120b\u200b,\n gemma-4-31B-it\ufeff ", "TEST_MODELS"),
            ["gpt-oss-120b", "gemma-4-31B-it"],
        )


if __name__ == "__main__":
    unittest.main()
