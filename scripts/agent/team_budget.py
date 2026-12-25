"""Dynamic quota ledger, 3-layer model selector, and partial-completion status reporting.

Designed for free-tier multi-provider AI teams running on GitHub Actions.
Zero external dependencies (Python 3.10+ standard library only).
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

LayerName = Literal["supervisor", "support_team", "worker_team"]
TaskState = Literal["PENDING", "IN_PROGRESS", "COMPLETED", "PARTIAL", "BLOCKED", "FAILED", "SKIPPED"]


@dataclass
class RouteQuotaState:
    """Tracks live usage, failures, cooldowns, and quarantine status for one model route."""
    route_id: str
    provider: str
    model: str
    capabilities: tuple[str, ...] = ()
    task_types: tuple[str, ...] = ()
    context_window: int | None = None
    supports_tools: bool = True
    token_budget: int = 60_000
    request_budget: int = 20
    tokens_used: int = 0
    requests_used: int = 0
    transient_failures: int = 0
    cooldown_until: float = 0.0
    quarantined: bool = False
    quarantine_reason: str = ""
    quality_tier: int = 2  # 1 = light/fast, 2 = balanced, 3 = strongest/flagship

    @property
    def token_ratio(self) -> float:
        return self.tokens_used / max(1, self.token_budget)

    @property
    def request_ratio(self) -> float:
        return self.requests_used / max(1, self.request_budget)

    @property
    def remaining_tokens(self) -> int:
        return max(0, self.token_budget - self.tokens_used)

    @property
    def remaining_requests(self) -> int:
        return max(0, self.request_budget - self.requests_used)

    def is_available(self, now: float | None = None) -> bool:
        ts = time.time() if now is None else now
        if self.quarantined or not self.supports_tools:
            return False
        if self.tokens_used >= self.token_budget or self.requests_used >= self.request_budget:
            return False
        return ts >= self.cooldown_until


@dataclass
class SubtaskOutcome:
    """Structured record for each delegated subtask (enables honest partial completion)."""
    subtask_id: str
    title: str
    layer: LayerName
    assigned_route: str
    provider: str
    state: TaskState = "PENDING"
    files_changed: list[str] = field(default_factory=list)
    summary: str = ""
    blocker_or_error: str = ""
    fallback_history: list[str] = field(default_factory=list)
    tokens_used: int = 0
    file_shas: dict[str, str] = field(default_factory=dict)


class ProviderQuotaLedger:
    """Prevents exhausting free-tier quotas across providers with circuit breakers."""

    def __init__(self, routes: list[RouteQuotaState], *, soft_limit_ratio: float = 0.70) -> None:
        self.routes: dict[str, RouteQuotaState] = {r.route_id: r for r in routes}
        self.soft_limit_ratio = soft_limit_ratio
        self.last_provider: str | None = None
        self.last_route_id: str | None = None
        self.last_model: str | None = None
        self.provider_calls: dict[str, int] = {}

    def record_call(
        self,
        route_id: str,
        *,
        tokens_used: int = 0,
        success: bool = True,
        error_code: str | None = None,
        daily_quota_hit: bool = False,
        transient_failure: bool = True,
        cooldown_seconds: float = 45.0,
    ) -> None:
        state = self.routes.get(route_id)
        if state is None:
            return
        state.requests_used += 1
        state.tokens_used += max(0, int(tokens_used))
        self.last_provider = state.provider
        self.last_route_id = state.route_id
        self.last_model = state.model
        self.provider_calls[state.provider] = self.provider_calls.get(state.provider, 0) + 1

        if success:
            state.transient_failures = 0
            return

        if daily_quota_hit or error_code == "429_DAILY":
            state.quarantined = True
            state.quarantine_reason = "Daily quota exhausted"
            return
        if not transient_failure:
            return

        state.transient_failures += 1
        backoff = cooldown_seconds * (2 ** min(state.transient_failures - 1, 3))
        state.cooldown_until = time.time() + backoff
        if state.transient_failures >= 3:
            state.quarantined = True
            state.quarantine_reason = f"Circuit breaker tripped after {state.transient_failures} failures ({error_code or 'unknown'})"

    def record_tokens(self, route_id: str, tokens_used: int) -> None:
        """Add reported token usage without counting a second request attempt."""
        state = self.routes.get(route_id)
        if state is not None:
            state.tokens_used += max(0, int(tokens_used))

    def rank_for_layer(
        self,
        layer: LayerName,
        *,
        work_type: str = "planning",
        required_capabilities: set[str] | None = None,
        avoid_provider: str | None = None,
    ) -> list[RouteQuotaState]:
        """Rank currently healthy models by layer needs, capability fit, budget, and diversity."""
        req = {c.lower() for c in (required_capabilities or set())}
        wt = work_type.strip().lower()
        now = time.time()
        candidates = [
            r for r in self.routes.values()
            if r.is_available(now) and req.issubset({c.lower() for c in r.capabilities})
        ]
        if not candidates:
            return []

        def score_key(r: RouteQuotaState) -> tuple[Any, ...]:
            caps = {c.lower() for c in r.capabilities}
            tts = {t.lower() for t in r.task_types}
            cap_hits = len(caps & req)
            wt_match = 1 if wt in tts else 0
            over_soft = 1 if max(r.token_ratio, r.request_ratio) >= self.soft_limit_ratio else 0
            avoid_hit = 1 if (avoid_provider and r.provider.casefold() == avoid_provider.casefold()) else 0
            same_as_last = 1 if (self.last_provider and r.provider.casefold() == self.last_provider.casefold()) else 0
            same_model_other_provider = 0 if (avoid_provider and r.provider.casefold() != avoid_provider.casefold() and self.last_model and r.model.casefold() == self.last_model.casefold()) else 1
            prov_usage = self.provider_calls.get(r.provider, 0)

            if layer == "supervisor":
                # Strongest planner/reasoner with healthy quota; prefer fresh provider
                return (
                    over_soft,
                    avoid_hit,
                    same_model_other_provider,
                    -r.quality_tier,
                    -wt_match,
                    -cap_hits,
                    -int("planning" in caps or "reasoning" in caps),
                    -(r.context_window or 0),
                    prov_usage,
                    same_as_last,
                    r.route_id,
                )
            if layer == "support_team":
                # Light/fast/abundant-budget models to protect the Supervisor's quota
                return (
                    over_soft,
                    avoid_hit,
                    same_model_other_provider,
                    -wt_match,
                    r.quality_tier,  # prefer lighter tier (1 before 3)
                    -r.remaining_tokens,
                    prov_usage,
                    same_as_last,
                    r.route_id,
                )
            # worker_team: best task fit first, then diversity, then remaining budget
            return (
                over_soft,
                avoid_hit,
                same_model_other_provider,
                -wt_match,
                -cap_hits,
                -r.quality_tier,
                prov_usage,
                same_as_last,
                -r.remaining_tokens,
                r.route_id,
            )

        return sorted(candidates, key=score_key)

    def supervisor_brief(self) -> list[dict[str, Any]]:
        """Compact JSON manifest given to the Supervisor so it plans within live free-tier limits."""
        now = time.time()
        return [
            {
                "route_id": r.route_id,
                "provider": r.provider,
                "model": r.model,
                "quality_tier": r.quality_tier,
                "capabilities": list(r.capabilities),
                "task_types": list(r.task_types),
                "context_window": r.context_window,
                "remaining_tokens": r.remaining_tokens,
                "remaining_requests": r.remaining_requests,
                "available": r.is_available(now),
                "quarantined_reason": r.quarantine_reason or None,
            }
            for r in sorted(self.routes.values(), key=lambda x: (-x.quality_tier, x.provider, x.route_id))
        ]


@dataclass
class TaskStatusReport:
    """Produces both machine-readable JSON and human-friendly Markdown progress reports."""
    target_repo: str
    branch: str
    prompt_summary: str
    supervisor_route: str
    subtasks: list[SubtaskOutcome] = field(default_factory=list)
    recommended_next_step: str = ""
    draft_pr_url: str = ""

    def overall_state(self) -> TaskState:
        if not self.subtasks:
            return "PENDING"
        states = {s.state for s in self.subtasks}
        if states == {"COMPLETED"}:
            return "COMPLETED"
        if "COMPLETED" in states or "PARTIAL" in states:
            return "PARTIAL"
        if "BLOCKED" in states:
            return "BLOCKED"
        return "FAILED"

    def to_markdown(self, ledger: ProviderQuotaLedger) -> str:
        overall = self.overall_state()
        completed = [s for s in self.subtasks if s.state == "COMPLETED"]
        incomplete = [s for s in self.subtasks if s.state != "COMPLETED"]

        lines = [
            "# AI Team — Task Status Report",
            "",
            f"- **Overall Status**: `{overall}`",
            f"- **Target Repository**: `{self.target_repo}`",
            f"- **Task Branch**: `{self.branch}`",
            f"- **Supervisor Route**: `{self.supervisor_route}`",
            f"- **Draft PR**: {self.draft_pr_url or 'Not created'}",
            "",
            "## Requested Task",
            "",
            self.prompt_summary.strip(),
            "",
            f"## Completed Subtasks ({len(completed)})",
            "",
        ]
        if completed:
            for s in completed:
                files = ", ".join(f"`{f}`" for f in s.files_changed) or "None"
                lines.append(f"- **[COMPLETED]** `{s.subtask_id}` — {s.title} ({s.layer} · `{s.assigned_route}`) · Files: {files}")
                if s.summary:
                    lines.append(f"  - {s.summary}")
        else:
            lines.append("- None completed in this run.")

        lines.extend(["", f"## Incomplete / Blocked / Failed Subtasks ({len(incomplete)})", ""])
        if incomplete:
            for s in incomplete:
                lines.append(f"- **[{s.state}]** `{s.subtask_id}` — {s.title} ({s.layer} · `{s.assigned_route}`)")
                if s.blocker_or_error:
                    lines.append(f"  - Reason: {s.blocker_or_error}")
                if s.fallback_history:
                    lines.append(f"  - Fallbacks tried: {', '.join(s.fallback_history)}")
        else:
            lines.append("- None — all subtasks completed.")

        lines.extend([
            "",
            "## Quota & Model Health Snapshot",
            "",
            "| Route | Provider | Tier | Tokens Used / Budget | Requests | Status |",
            "|---|---|---|---|---|---|",
        ])
        for row in ledger.supervisor_brief():
            r = ledger.routes[row["route_id"]]
            status = "OK" if row["available"] else (row["quarantined_reason"] or "COOLDOWN/EXHAUSTED")
            lines.append(
                f"| `{r.route_id}` | {r.provider} | {r.quality_tier} | "
                f"{r.tokens_used:,} / {r.token_budget:,} | {r.requests_used}/{r.request_budget} | {status} |"
            )

        lines.extend([
            "",
            "## Recommended Next Step",
            "",
            self.recommended_next_step or "Review completed changes in the draft PR, then re-run only the incomplete subtasks once quotas reset.",
            "",
        ])
        return "\n".join(lines)

    def write(self, output_dir: Path, ledger: ProviderQuotaLedger) -> tuple[Path, Path]:
        output_dir.mkdir(parents=True, exist_ok=True)
        md_path = output_dir / "TASK_STATUS_REPORT.md"
        json_path = output_dir / "task_status.json"
        md_path.write_text(self.to_markdown(ledger), encoding="utf-8")
        payload = {
            "overall_status": self.overall_state(),
            "target_repo": self.target_repo,
            "branch": self.branch,
            "supervisor_route": self.supervisor_route,
            "draft_pr_url": self.draft_pr_url,
            "subtasks": [s.__dict__ for s in self.subtasks],
            "quota_snapshot": ledger.supervisor_brief(),
            "recommended_next_step": self.recommended_next_step,
        }
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return md_path, json_path
