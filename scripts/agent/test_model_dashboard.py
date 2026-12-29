"""Offline tests for the model health Markdown dashboard."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from render_model_dashboard import build_dashboard, render_dashboard


class ModelDashboardTests(unittest.TestCase):
    def test_dashboard_counts_status_tiers_and_utc_usage(self):
        payload = {"routes": [
            {"route_id":"r1","provider":"Alpha","quality_tier":1,"status":"ok","attempts":2,"successes":2,"requests_day":4,"tokens_day":1200,"requests_month":18,"tokens_month":5100,"last_updated_utc":"2026-12-29T10:00:00Z"},
            {"route_id":"r2","provider":"Alpha","quality_tier":3,"status":"cooldown","attempts":1,"successes":0,"requests_day":1,"requests_month":3},
            {"route_id":"r3","provider":"Beta","quality_tier":3,"quarantined":True,"quarantine_reason":"Daily quota exhausted","requests_day":0,"requests_month":0},
        ]}
        text = build_dashboard(payload, now=datetime(2026,12,29,12,30,tzinfo=timezone.utc))
        self.assertIn("2026-12-29 12:30:00 UTC", text)
        self.assertIn("**Routes:** 3", text)
        self.assertIn("**Healthy:** 1", text)
        self.assertIn("**Cooling or quarantined:** 2", text)
        self.assertIn("**Tier 3 protected routes:** 2", text)
        self.assertIn("| r1 | Alpha | 1 | healthy |", text)
        self.assertIn("| r2 | Alpha | 3 | cooling |", text)
        self.assertIn("| r3 | Beta | 3 | quarantined |", text)
        self.assertNotIn("| r1 | Alpha | 1 | cooling |", text)
        self.assertIn("| Today (UTC) | Month (UTC) |", text)
        self.assertIn("4 req / 1200 tok", text)
        self.assertIn("18 req / 5100 tok", text)
        self.assertIn("not live billing data", text)

    def test_render_reads_only_local_cache_and_writes_markdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            cache=root/"provider_health_cache.json"
            output=root/"MODEL_HEALTH_DASHBOARD.md"
            cache.write_text('{"routes":[{"route_id":"local","provider":"Offline","quality_tier":2,"status":"healthy"}]}',encoding="utf-8")
            with patch("urllib.request.urlopen", side_effect=AssertionError("network access forbidden")):
                render_dashboard(cache, output)
            self.assertTrue(output.is_file())
            self.assertIn("| local | Offline | 2 | healthy |", output.read_text(encoding="utf-8"))

    def test_missing_cache_produces_empty_dashboard(self):
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)/"dashboard.md"
            render_dashboard(Path(directory)/"missing.json", output)
            self.assertIn("**Routes:** 0", output.read_text(encoding="utf-8"))
            self.assertIn("no cache data", output.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
