"""Offline regression coverage for Phase 5 V2 orchestration features."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import supervisor_orchestrator as orchestrator
from team_budget import (
    ProviderQuotaLedger,
    RouteQuotaState,
    expire_quarantines,
    load_provider_health_cache,
    load_repo_map_cache,
    save_provider_health_cache,
    save_repo_map_cache,
)


class Phase5ParallelDispatchTests(unittest.TestCase):
    def setUp(self):
        self.routes = {
            "route-a": SimpleNamespace(provider="ProviderA", supports_tools=True),
            "route-b": SimpleNamespace(provider="ProviderB", supports_tools=True),
            "route-c": SimpleNamespace(provider="ProviderC", supports_tools=True),
        }

    def test_disjoint_independent_different_provider_tasks_run_concurrently(self):
        tasks = [
            {"agent_id": "a", "route": "route-a", "target_files": ["docs/a.md"], "depends_on": [], "capabilities": ["repo.read"]},
            {"agent_id": "b", "route": "route-b", "target_files": ["docs/b.md"], "depends_on": [], "capabilities": ["repo.read"]},
        ]
        barrier = threading.Barrier(2)
        observed = []
        lock = threading.Lock()

        def execute(task):
            barrier.wait(timeout=2)
            with lock:
                observed.append(task["agent_id"])
            return task["agent_id"]

        results = orchestrator.dispatch_independent_subtasks(
            tasks, execute, route_catalog=self.routes, max_workers=9
        )
        self.assertEqual(results, ["a", "b"])
        self.assertEqual(set(observed), {"a", "b"})

    def test_overlapping_scopes_fall_back_to_sequential(self):
        tasks = [
            {"route": "route-a", "target_files": ["docs/shared.md"], "depends_on": [], "capabilities": ["repo.read"]},
            {"route": "route-b", "target_files": ["docs/shared.md"], "depends_on": [], "capabilities": ["repo.read"]},
        ]
        active = 0
        max_active = 0
        lock = threading.Lock()

        def execute(task):
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.03)
            with lock:
                active -= 1
            return task["route"]

        results = orchestrator.dispatch_independent_subtasks(tasks, execute, route_catalog=self.routes)
        self.assertEqual(results, ["route-a", "route-b"])
        self.assertEqual(max_active, 1)

    def test_dependencies_same_provider_and_write_scope_fail_closed(self):
        base = {"route": "route-a", "target_files": ["docs/a.md"], "depends_on": [], "capabilities": ["repo.read"]}
        dependent = {**base, "route": "route-b", "target_files": ["docs/b.md"], "depends_on": ["a"]}
        same_provider = {**base, "route": "route-c", "target_files": ["docs/b.md"]}
        write_scope = {**base, "route": "route-b", "target_files": ["docs/b.md"], "capabilities": ["repo.write"]}
        same_provider_routes = {**self.routes, "route-c": SimpleNamespace(provider="ProviderA", supports_tools=True)}
        self.assertFalse(orchestrator.can_parallelize_subtasks([base, dependent], self.routes))
        self.assertFalse(orchestrator.can_parallelize_subtasks([base, same_provider], same_provider_routes))
        self.assertFalse(orchestrator.can_parallelize_subtasks([base, write_scope], self.routes))


class Phase5PersistentCacheTests(unittest.TestCase):
    def _ledger(self):
        return ProviderQuotaLedger([
            RouteQuotaState(route_id="route-a", provider="ProviderA", model="model-a"),
            RouteQuotaState(route_id="route-b", provider="ProviderB", model="model-b"),
        ])

    def test_health_cache_round_trip_contains_no_secret_or_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "provider_health_cache.json"
            source = self._ledger()
            route = source.routes["route-a"]
            route.quarantined = True
            route.quarantine_reason = "Daily quota exhausted"
            route.quarantine_expires_at = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
            route.attempts = 7
            route.successes = 5
            route.json_errors = 1
            route.avg_latency_ms = 120.5
            route.avg_tokens = 44.0
            save_provider_health_cache(path, source)
            serialized = path.read_text(encoding="utf-8")
            self.assertNotIn("API_KEY", serialized)
            self.assertNotIn("secret-value", serialized)
            self.assertNotIn("private prompt text", serialized)

            restored = self._ledger()
            ids = load_provider_health_cache(path, restored)
            self.assertEqual(ids, ["route-a"])
            loaded = restored.routes["route-a"]
            self.assertTrue(loaded.quarantined)
            self.assertEqual(loaded.attempts, 7)
            self.assertEqual(loaded.successes, 5)
            self.assertEqual(loaded.json_errors, 1)
            self.assertEqual(loaded.avg_latency_ms, 120.5)

    def test_expired_daily_quarantine_is_not_restored_and_is_auto_expired(self):
        ledger = self._ledger()
        route = ledger.routes["route-a"]
        route.quarantined = True
        route.quarantine_reason = "Daily quota exhausted"
        route.quarantine_expires_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        expired = expire_quarantines(ledger)
        self.assertEqual(expired, ["route-a"])
        self.assertFalse(route.quarantined)
        self.assertEqual(route.quarantine_expires_at, "")

    def test_expired_health_cache_entry_is_not_restored(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "provider_health_cache.json"
            source = self._ledger()
            route = source.routes["route-a"]
            route.quarantined = True
            route.quarantine_reason = "Daily quota exhausted"
            route.quarantine_expires_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            save_provider_health_cache(path, source)
            restored = self._ledger()
            self.assertEqual(load_provider_health_cache(path, restored), [])
            self.assertFalse(restored.routes["route-a"].quarantined)

    def test_repo_map_cache_requires_exact_repository_and_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "repo_map_cache.json"
            summary = {"directories": ["docs", "scripts/agent"], "files": ["README.md", "docs/guide.md"]}
            save_repo_map_cache(path, target_repo="owner/repo", commit_sha="abc123", summary=summary)
            self.assertEqual(load_repo_map_cache(path, target_repo="owner/repo", commit_sha="abc123"), summary)
            self.assertIsNone(load_repo_map_cache(path, target_repo="other/repo", commit_sha="abc123"))
            self.assertIsNone(load_repo_map_cache(path, target_repo="owner/repo", commit_sha="def456"))


class Phase5ResumeTests(unittest.TestCase):
    def test_completed_subtasks_require_matching_current_file_blob_shas(self):
        binding = {
            "target_repo": "owner/repo",
            "task_fingerprint": orchestrator.normalized_task_fingerprint("same task"),
            "base_sha": "f" * 40,
        }
        tracked_file = "scripts/agent/team_budget.py"
        current_blob_sha = "a568e53cca29f5b153323bec69d60d9b1ecdca5e"
        completed = {
            "subtask_id": "done-1",
            "title": "Finished",
            "state": "COMPLETED",
            "files_changed": [tracked_file],
            "file_shas": {tracked_file: current_blob_sha},
        }
        pending = {"subtask_id": "pending-1", "title": "Pending", "state": "PENDING"}
        blocked = {"subtask_id": "blocked-1", "title": "Blocked", "state": "BLOCKED"}

        def parse(subtasks):
            raw = json.dumps({**binding, "subtasks": subtasks})
            # Keep this regression independent of unrelated source edits that change Git blob IDs.
            with patch.object(orchestrator, "_current_blob_sha", return_value=current_blob_sha):
                return orchestrator.parse_resume_status_json(raw, **binding)

        rows, ids, message = parse([completed, pending, blocked])
        self.assertEqual(ids, {"done-1"})
        self.assertEqual(len(rows), 1)
        self.assertIn("COMPLETED (resumed)", rows[0].summary)
        self.assertIn("1 completed", message)
        self.assertEqual(rows[0].file_shas, {tracked_file: current_blob_sha})

        missing_sha = {**completed, "file_shas": {}}
        rows, ids, message = parse([missing_sha])
        self.assertEqual(rows, [])
        self.assertEqual(ids, set())
        self.assertIn("malformed or unverified", message)

        mismatched_sha = {**completed, "file_shas": {tracked_file: "0" * 40}}
        rows, ids, message = parse([mismatched_sha])
        self.assertEqual(rows, [])
        self.assertEqual(ids, set())
        self.assertIn("malformed or unverified", message)

        malformed_sha = {**completed, "file_shas": {tracked_file: "not-a-git-sha"}}
        rows, ids, message = parse([malformed_sha])
        self.assertEqual(rows, [])
        self.assertEqual(ids, set())
        self.assertIn("malformed or unverified", message)

    def test_empty_and_malformed_resume_inputs_fail_safe_to_full_execution(self):
        binding = {
            "target_repo": "owner/repo",
            "task_fingerprint": orchestrator.normalized_task_fingerprint("same task"),
            "base_sha": "f" * 40,
        }
        for raw in ("", "{bad json"):
            rows, ids, message = orchestrator.parse_resume_status_json(raw, **binding)
            self.assertEqual(rows, [])
            self.assertEqual(ids, set())
            self.assertTrue(message)


class Phase5AdaptiveTelemetryTests(unittest.TestCase):
    def test_reliability_bonus_and_json_penalty_respect_hard_gates(self):
        routes = [
            RouteQuotaState(route_id="reliable", provider="A", model="same", capabilities=("tool_calling",), task_types=("implementation",), quality_tier=2),
            RouteQuotaState(route_id="malformed", provider="B", model="other", capabilities=("tool_calling",), task_types=("implementation",), quality_tier=2),
            RouteQuotaState(route_id="no-tools", provider="C", model="third", capabilities=("tool_calling",), task_types=("implementation",), supports_tools=False, quality_tier=2),
            RouteQuotaState(route_id="quarantined", provider="D", model="fourth", capabilities=("tool_calling",), task_types=("implementation",), quality_tier=2),
        ]
        ledger = ProviderQuotaLedger(routes)
        for _ in range(8):
            ledger.record_call("reliable", success=True)
            ledger.record_call("malformed", success=False, json_error=True, transient_failure=False)
        ledger.routes["quarantined"].quarantined = True
        ranked = ledger.rank_for_layer("worker_team", work_type="implementation", required_capabilities={"tool_calling"})
        ids = [item.route_id for item in ranked]
        self.assertEqual(ids[0], "reliable")
        self.assertNotIn("no-tools", ids)
        self.assertNotIn("quarantined", ids)


class Phase5FastPathTests(unittest.TestCase):
    def test_tiny_document_and_typo_tasks_are_eligible(self):
        self.assertTrue(orchestrator.is_fast_path_eligible(
            "Fix the typo in README.md", ["README.md"]
        ))
        self.assertTrue(orchestrator.is_fast_path_eligible(
            "Correct spelling in docs/guide.md", ["docs/guide.md"]
        ))

    def test_security_workflow_permissions_and_multifile_tasks_are_rejected(self):
        cases = [
            ("Fix typo in README.md and update workflow security permissions", ["README.md"]),
            ("Correct spelling in README.md", ["README.md", "docs/guide.md"]),
            ("Minor comment in docs/guide.md for authentication", ["docs/guide.md"]),
            ("Update workflow wording typo in docs/guide.md", ["docs/guide.md"]),
            ("Fix typo in README.md", ["../README.md"]),
        ]
        for task, files in cases:
            with self.subTest(task=task, files=files):
                self.assertFalse(orchestrator.is_fast_path_eligible(task, files))


if __name__ == "__main__":
    unittest.main()
