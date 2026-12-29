"""Dynamic quota ledger, 3-layer model selector, and partial-completion status reporting.

Designed for free-tier multi-provider AI teams running on GitHub Actions.
Zero external dependencies (Python 3.10+ standard library only).
"""
from __future__ import annotations

import json
import hashlib
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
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
    quarantine_expires_at: str = ""
    attempts: int = 0
    successes: int = 0
    json_errors: int = 0
    avg_latency_ms: float = 0.0
    avg_tokens: float = 0.0
    tokens_run: int = 0
    requests_run: int = 0
    tokens_day: int = 0
    requests_day: int = 0
    usage_day_utc: str = ""
    tokens_month: int = 0
    requests_month: int = 0
    usage_month_utc: str = ""
    status: str = "unused"
    last_error: str = ""
    last_updated_utc: str = ""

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
        # provider.casefold() -> UTC YYYY-MM-DD; non-secret account-level quota state.
        self.provider_daily_exhaustion: dict[str, str] = {}
        self.lock = threading.RLock()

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
        latency_ms: float | None = None,
        json_error: bool = False,
        daily_reset_at: str | None = None,
    ) -> None:
        with self.lock:
            state = self.routes.get(route_id)
            if state is None:
                return
            current = datetime.now(timezone.utc)
            day_key = current.strftime("%Y-%m-%d")
            month_key = current.strftime("%Y-%m")
            if state.usage_day_utc != day_key:
                state.tokens_day = 0
                state.requests_day = 0
                state.usage_day_utc = day_key
            if state.usage_month_utc != month_key:
                state.tokens_month = 0
                state.requests_month = 0
                state.usage_month_utc = month_key
            used_tokens = max(0, int(tokens_used))
            state.requests_used += 1
            state.tokens_used += used_tokens
            state.requests_run += 1
            state.tokens_run += used_tokens
            state.requests_day += 1
            state.tokens_day += used_tokens
            state.requests_month += 1
            state.tokens_month += used_tokens
            state.status = "ok" if success else "error"
            state.last_error = "" if success else str(error_code or ("daily_quota" if daily_quota_hit else "provider_error"))[:160]
            state.last_updated_utc = current.isoformat().replace("+00:00", "Z")
            if state.tokens_used >= state.token_budget:
                state.quarantined = True
                state.quarantine_reason = "Token budget exhausted"
            state.attempts += 1
            state.avg_tokens = _rolling_average(state.avg_tokens, state.attempts, max(0, int(tokens_used)))
            if latency_ms is not None and latency_ms >= 0:
                state.avg_latency_ms = _rolling_average(state.avg_latency_ms, state.attempts, float(latency_ms))
            if json_error:
                state.json_errors += 1
            self.last_provider = state.provider
            self.last_route_id = state.route_id
            self.last_model = state.model
            self.provider_calls[state.provider] = self.provider_calls.get(state.provider, 0) + 1

            if success:
                state.successes += 1
                state.transient_failures = 0
                return

            permanent_reason = _permanent_quarantine_reason(error_code)
            if permanent_reason:
                state.quarantined = True
                state.quarantine_reason = permanent_reason
                state.quarantine_expires_at = ""
                return

            if daily_quota_hit or error_code == "429_DAILY":
                state.quarantined = True
                state.quarantine_reason = "Daily quota exhausted"
                state.quarantine_expires_at = _normalize_utc_timestamp(
                    daily_reset_at or (
                        datetime.combine(current.date() + timedelta(days=1), datetime.min.time(), timezone.utc)
                    ).isoformat()
                )
                self.provider_daily_exhaustion[state.provider.casefold()] = day_key
                return
            if not transient_failure:
                return

            state.transient_failures += 1
            backoff = cooldown_seconds * (2 ** min(state.transient_failures - 1, 3))
            state.cooldown_until = time.time() + backoff
            if state.transient_failures >= 3:
                state.quarantined = True
                state.quarantine_reason = f"Circuit breaker tripped after {state.transient_failures} failures ({error_code or 'unknown'})"

    def mark_provider_daily_exhausted(self, provider: str, *, now: datetime | None = None) -> None:
        """Trip a provider-wide daily circuit breaker using a UTC date key only."""
        if not provider.strip():
            return
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self.lock:
            self.provider_daily_exhaustion[provider.casefold()] = current.strftime("%Y-%m-%d")

    def is_provider_daily_exhausted(self, provider: str, *, now: datetime | None = None) -> bool:
        """Return true only while the provider's stored exhaustion date matches today's UTC date."""
        if not provider.strip():
            return False
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        day_key = current.strftime("%Y-%m-%d")
        key = provider.casefold()
        with self.lock:
            saved_day = self.provider_daily_exhaustion.get(key, "")
            if saved_day and saved_day != day_key:
                self.provider_daily_exhaustion.pop(key, None)
                return False
            return saved_day == day_key

    def can_start_request(self, route_id: str, *, estimated_tokens: int = 0) -> bool:
        """Fail closed before sending a request that cannot fit route or provider daily quota."""
        with self.lock:
            state = self.routes.get(route_id)
            if state is None or self.is_provider_daily_exhausted(state.provider):
                return False
            if state.tokens_used >= state.token_budget:
                state.quarantined = True
                state.quarantine_reason = "Token budget exhausted"
                return False
            if (
                state.quarantined or not state.supports_tools
                or state.requests_used >= state.request_budget
                or time.time() < state.cooldown_until
            ):
                return False
            if max(0, int(estimated_tokens)) > state.remaining_tokens:
                state.quarantined = True
                state.quarantine_reason = "Token budget exhausted (estimated request exceeds remaining budget)"
                return False
            return True

    def record_tokens(self, route_id: str, tokens_used: int) -> None:
        """Add reported token usage without counting a second request attempt."""
        with self.lock:
            state = self.routes.get(route_id)
            if state is not None:
                current = datetime.now(timezone.utc)
                day_key = current.strftime("%Y-%m-%d")
                month_key = current.strftime("%Y-%m")
                if state.usage_day_utc != day_key:
                    state.tokens_day = 0
                    state.requests_day = 0
                    state.usage_day_utc = day_key
                if state.usage_month_utc != month_key:
                    state.tokens_month = 0
                    state.requests_month = 0
                    state.usage_month_utc = month_key
                used_tokens = max(0, int(tokens_used))
                state.tokens_used += used_tokens
                state.tokens_run += used_tokens
                state.tokens_day += used_tokens
                state.tokens_month += used_tokens
                state.last_updated_utc = current.isoformat().replace("+00:00", "Z")
                if state.tokens_used >= state.token_budget:
                    state.quarantined = True
                    state.quarantine_reason = "Token budget exhausted"

    def rank_for_layer(
        self,
        layer: LayerName,
        *,
        work_type: str = "planning",
        required_capabilities: set[str] | None = None,
        avoid_provider: str | None = None,
    ) -> list[RouteQuotaState]:
        """Rank currently healthy models by layer needs, capability fit, budget, and diversity."""
        with self.lock:
            req = {c.lower() for c in (required_capabilities or set())}
            wt = work_type.strip().lower()
            now = time.time()
            candidates = [
                r for r in self.routes.values()
                if r.is_available(now)
                and not self.is_provider_daily_exhausted(r.provider)
                and req.issubset({c.lower() for c in r.capabilities})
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
                # Bounded telemetry adjustment; hard availability/capability gates run first.
                reliability = r.successes / max(1, r.attempts)
                json_error_rate = r.json_errors / max(1, r.attempts)
                adaptive_bonus = max(-0.15, min(0.15, (reliability - 0.5) * 0.20 - json_error_rate * 0.10))

                if layer == "supervisor":
                    # Task fit, quality, and provider diversity precede adaptive telemetry.
                    return (
                        over_soft,
                        -wt_match,
                        -r.quality_tier,
                        avoid_hit,
                        same_model_other_provider,
                        -cap_hits,
                        -int("planning" in caps or "reasoning" in caps),
                        -(r.context_window or 0),
                        prov_usage,
                        same_as_last,
                        -adaptive_bonus,
                        r.route_id,
                    )
                if layer == "support_team":
                    # Task fit, quality, and provider diversity precede adaptive telemetry.
                    return (
                        over_soft,
                        -wt_match,
                        r.quality_tier,  # prefer lighter tier (1 before 3)
                        avoid_hit,
                        same_model_other_provider,
                        -r.remaining_tokens,
                        prov_usage,
                        same_as_last,
                        -adaptive_bonus,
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
                    -adaptive_bonus,
                    r.route_id,
                )

            return sorted(candidates, key=score_key)

    def supervisor_brief(self) -> list[dict[str, Any]]:
        """Compact JSON manifest given to the Supervisor so it plans within live free-tier limits."""
        with self.lock:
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
                    "usage": {
                        "run": {"tokens": r.tokens_run, "requests": r.requests_run},
                        "daily": {"utc_date": r.usage_day_utc, "tokens": r.tokens_day, "requests": r.requests_day},
                        "monthly": {"utc_month": r.usage_month_utc, "tokens": r.tokens_month, "requests": r.requests_month},
                    },
                    "status": r.status,
                    "last_error": r.last_error,
                    "last_updated_utc": r.last_updated_utc,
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
            "| Route | Provider | Tier | Run | Today (UTC) | Month (UTC) | Status |",
            "|---|---|---:|---:|---:|---:|---|",
        ])
        brief = ledger.supervisor_brief()
        used_or_failed = [
            row for row in brief
            if row["usage"]["run"]["requests"] or row["usage"]["daily"]["requests"]
            or row["usage"]["monthly"]["requests"] or row["status"] != "unused"
            or row["last_error"]
        ]
        for row in used_or_failed:
            r = ledger.routes[row["route_id"]]
            status = row["status"].upper()
            if row["last_error"]:
                status += ": " + row["last_error"]
            usage = row["usage"]
            run = usage["run"]
            daily = usage["daily"]
            monthly = usage["monthly"]
            lines.append(
                f"| `{r.route_id}` | {r.provider} | {r.quality_tier} | "
                f"{run['tokens']:,} tok / {run['requests']} req | "
                f"{daily['tokens']:,} tok / {daily['requests']} req ({daily['utc_date'] or 'n/a'}) | "
                f"{monthly['tokens']:,} tok / {monthly['requests']} req ({monthly['utc_month'] or 'n/a'}) | {status} |"
            )
        unused_healthy = sum(1 for row in brief if row["route_id"] not in {item["route_id"] for item in used_or_failed} and row["available"])
        lines.append(f"\n- Healthy routes not used: **{unused_healthy}**.")
        lines.append("- Daily/monthly totals are local estimates of AI Team calls, not live provider-dashboard quota readings.")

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
            "quota_usage": {
                row["route_id"]: {
                    "run": row["usage"]["run"],
                    "daily": row["usage"]["daily"],
                    "monthly": row["usage"]["monthly"],
                    "status": row["status"],
                    "last_error": row["last_error"],
                    "last_updated_utc": row["last_updated_utc"],
                }
                for row in ledger.supervisor_brief()
            },
            "recommended_next_step": self.recommended_next_step,
        }
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return md_path, json_path


def classify_permanent_route_error(error: object) -> str:
    """Return a stable code for model IDs/endpoints that cannot work with this API."""
    message = str(error or "").casefold()
    if re.search(r"(?<!\d)410(?!\d)", message) or "end of life" in message or "end-of-life" in message:
        return "HTTP_410_EOL"
    if re.search(r"(?<!\d)404(?!\d)", message) and ("model" in message or "not found" in message):
        return "HTTP_404_MODEL_NOT_FOUND"
    if re.search(r"(?<!\d)400(?!\d)", message) and "bidigeneratecontent" in message:
        return "HTTP_400_WEBSOCKET_ONLY"
    return ""


def _permanent_quarantine_reason(error_code: str | None) -> str:
    reasons = {
        "HTTP_410_EOL": "Permanent unavailable: HTTP 410 Gone / model end of life",
        "HTTP_404_MODEL_NOT_FOUND": "Permanent unavailable: HTTP 404 Not Found / model not found",
        "HTTP_400_WEBSOCKET_ONLY": "Permanent unavailable: HTTP 400 bidiGenerateContent requires WebSocket",
    }
    return reasons.get(str(error_code or ""), "")


def compact_pull_request_body(body: str, *, max_chars: int = 50000, artifact_note: str = "") -> str:
    """Keep review-critical PR sections while enforcing a hard character ceiling."""
    if max_chars < 256:
        raise ValueError("max_chars must be at least 256.")
    note = artifact_note.strip() or "The complete TASK_STATUS_REPORT.md is available in this workflow run's Artifacts."
    suffix = "\n\n---\n\n" + note
    source = str(body or "")
    if len(source) + len(suffix) <= max_chars:
        return source + suffix

    sections: list[tuple[str, str]] = []
    current_heading = ""
    current_lines: list[str] = []
    for line in source.splitlines():
        if line.startswith("#"):
            if current_lines:
                sections.append((current_heading, "\n".join(current_lines)))
            current_heading = line
            current_lines = [line]
        else:
            current_lines.append(line)
    if current_lines:
        sections.append((current_heading, "\n".join(current_lines)))

    budget = max_chars - len(suffix) - 80
    selected: list[str] = []
    used = 0

    def add_chunk(chunk: str, limit: int) -> None:
        nonlocal used
        remaining = budget - used
        if remaining <= 0:
            return
        piece = chunk[:min(limit, remaining)]
        if piece:
            selected.append(piece)
            used += len(piece) + 2

    # The report's opening summary and task identity are the most useful context.
    add_chunk(source[:min(7000, budget // 4)], 7000)
    priority = ("summary", "status", "file", "completed", "remaining", "pending", "subtask", "task")
    for heading, content in sections:
        if not heading or not any(word in heading.casefold() for word in priority):
            continue
        if content[:300] in selected:
            continue
        add_chunk("\n\n" + content, 12000)

    if used < min(12000, budget):
        add_chunk("\n\n" + source[7000:], min(12000, budget - used))
    compacted = "\n\n".join(selected)
    marker = "\n\n[PR body shortened to stay within GitHub's 50,000-character safety limit.]"
    result = compacted[:max_chars - len(suffix) - len(marker)] + marker + suffix
    return result[:max_chars]


def _rolling_average(previous: float, count: int, value: float) -> float:
    """Stable incremental average with no unbounded sample history."""
    return previous + (value - previous) / max(1, count)


def _normalize_utc_timestamp(value: str) -> str:
    """Validate and normalize an ISO timestamp to UTC."""
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("UTC expiry timestamps must include a timezone.")
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def expire_quarantines(ledger: ProviderQuotaLedger, *, now: datetime | None = None) -> list[str]:
    """Clear only expired daily-quota quarantines; circuit-breaker quarantines remain."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    expired: list[str] = []
    with ledger.lock:
        for route in ledger.routes.values():
            if route.quarantined and route.quarantine_reason == "Daily quota exhausted" and route.quarantine_expires_at:
                expiry = datetime.fromisoformat(route.quarantine_expires_at.replace("Z", "+00:00"))
                if expiry.astimezone(timezone.utc) <= current:
                    route.quarantined = False
                    route.quarantine_reason = ""
                    route.quarantine_expires_at = ""
                    route.transient_failures = 0
                    expired.append(route.route_id)
    return expired


def save_provider_health_cache(path: str | Path, ledger: ProviderQuotaLedger) -> Path:
    """Persist non-secret route health and telemetry; never serialize credentials or prompts."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    with ledger.lock:
        for route in ledger.routes.values():
            rows.append({
                "route_id": route.route_id,
                "provider": route.provider,
                "model": route.model,
                "quality_tier": route.quality_tier,
                "quarantined": bool(route.quarantined),
                "quarantine_reason": (
                    route.quarantine_reason
                    if route.quarantine_reason == "Daily quota exhausted"
                    or route.quarantine_reason.startswith("Permanent unavailable:")
                    else ""
                ),
                "quarantine_expires_at": route.quarantine_expires_at,
                "attempts": route.attempts,
                "successes": route.successes,
                "json_errors": route.json_errors,
                "avg_latency_ms": route.avg_latency_ms,
                "avg_tokens": route.avg_tokens,
                "tokens_run": route.tokens_run,
                "requests_run": route.requests_run,
                "tokens_day": route.tokens_day,
                "requests_day": route.requests_day,
                "usage_day_utc": route.usage_day_utc,
                "tokens_month": route.tokens_month,
                "requests_month": route.requests_month,
                "usage_month_utc": route.usage_month_utc,
                "status": route.status,
                "last_error": route.last_error,
                "last_updated_utc": route.last_updated_utc,
            })
        provider_daily = {
            provider: day
            for provider, day in ledger.provider_daily_exhaustion.items()
            if day == datetime.now(timezone.utc).strftime("%Y-%m-%d")
        }
    _atomic_json_write(target, {
        "version": 3,
        "routes": rows,
        "provider_daily_exhaustion": provider_daily,
    })
    return target


def load_provider_health_cache(path: str | Path, ledger: ProviderQuotaLedger, *, now: datetime | None = None) -> list[str]:
    """Restore matching route telemetry and unexpired daily-429 quarantines only."""
    source = Path(path)
    if not source.is_file():
        return []
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("version") not in {1, 2, 3} or not isinstance(payload.get("routes"), list):
        raise ValueError("Invalid provider health cache schema.")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    day_key = current.strftime("%Y-%m-%d")
    restored: list[str] = []
    with ledger.lock:
        saved_provider_days = payload.get("provider_daily_exhaustion", {})
        ledger.provider_daily_exhaustion = {
            str(provider).casefold(): str(day)
            for provider, day in saved_provider_days.items()
            if isinstance(provider, str) and isinstance(day, str) and day == day_key
        } if isinstance(saved_provider_days, dict) else {}
        for row in payload["routes"]:
            if not isinstance(row, dict):
                continue
            route = ledger.routes.get(str(row.get("route_id", "")))
            if route is None or route.provider != row.get("provider") or route.model != row.get("model"):
                continue
            route.attempts = max(0, int(row.get("attempts", 0)))
            route.successes = max(0, min(route.attempts, int(row.get("successes", 0))))
            route.json_errors = max(0, min(route.attempts, int(row.get("json_errors", 0))))
            route.avg_latency_ms = max(0.0, float(row.get("avg_latency_ms", 0.0)))
            route.avg_tokens = max(0.0, float(row.get("avg_tokens", 0.0)))
            day_key = current.strftime("%Y-%m-%d")
            month_key = current.strftime("%Y-%m")
            if row.get("usage_day_utc") == day_key:
                route.tokens_day = max(0, int(row.get("tokens_day", 0)))
                route.requests_day = max(0, int(row.get("requests_day", 0)))
                route.usage_day_utc = day_key
            else:
                route.tokens_day = route.requests_day = 0
                route.usage_day_utc = day_key
            if row.get("usage_month_utc") == month_key:
                route.tokens_month = max(0, int(row.get("tokens_month", 0)))
                route.requests_month = max(0, int(row.get("requests_month", 0)))
                route.usage_month_utc = month_key
            else:
                route.tokens_month = route.requests_month = 0
                route.usage_month_utc = month_key
            route.status = str(row.get("status", "unused"))[:24]
            route.last_error = str(row.get("last_error", ""))[:160]
            route.last_updated_utc = str(row.get("last_updated_utc", ""))[:40]
            # tokens_run/requests_run intentionally start at zero for each new process/run.
            expiry_text = str(row.get("quarantine_expires_at", "") or "")
            saved_reason = str(row.get("quarantine_reason", "") or "")
            if row.get("quarantined") and saved_reason.startswith("Permanent unavailable:"):
                route.quarantined = True
                route.quarantine_reason = saved_reason
                route.quarantine_expires_at = ""
                restored.append(route.route_id)
            elif row.get("quarantined") and saved_reason == "Daily quota exhausted" and expiry_text:
                expiry = datetime.fromisoformat(_normalize_utc_timestamp(expiry_text).replace("Z", "+00:00"))
                if expiry.astimezone(timezone.utc) > current:
                    route.quarantined = True
                    route.quarantine_reason = "Daily quota exhausted"
                    route.quarantine_expires_at = expiry.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
                    restored.append(route.route_id)
    return restored


def repo_map_cache_path(cache_dir: str | Path, *, target_repo: str, base_branch: str, commit_sha: str) -> Path:
    """Return a collision-resistant path keyed by repository, base branch, and commit."""
    if not target_repo or not base_branch or not commit_sha:
        raise ValueError("target_repo, base_branch, and commit_sha are required.")
    identity = "\0".join((target_repo.casefold(), base_branch, commit_sha.lower()))
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return Path(cache_dir) / "repo_map_cache" / f"{key}.json"


def save_repo_map_cache(path: str | Path, *, target_repo: str, commit_sha: str, summary: dict[str, Any], base_branch: str = "main") -> Path:
    """Persist compact repository metadata keyed by repository, base branch, and commit SHA."""
    if not target_repo or not base_branch or not commit_sha or not isinstance(summary, dict):
        raise ValueError("target_repo, base_branch, commit_sha, and a summary object are required.")
    safe_summary = {
        "directories": [str(x)[:240] for x in summary.get("directories", [])[:200]],
        "files": [str(x)[:240] for x in summary.get("files", [])[:1000]],
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    _atomic_json_write(target, {
        "version": 2, "target_repo": target_repo, "commit_sha": commit_sha,
        "base_branch": base_branch, "summary": safe_summary,
    })
    return target


def load_repo_map_cache(path: str | Path, *, target_repo: str, commit_sha: str, base_branch: str = "main") -> dict[str, Any] | None:
    """Load a repo map only for the exact repository, base branch, and commit SHA."""
    source = Path(path)
    if not source.is_file():
        return None
    payload = json.loads(source.read_text(encoding="utf-8"))
    if (
        not isinstance(payload, dict) or payload.get("version") != 2
        or payload.get("target_repo") != target_repo or payload.get("commit_sha") != commit_sha
        or payload.get("base_branch") != base_branch
        or not isinstance(payload.get("summary"), dict)
    ):
        return None
    summary = payload["summary"]
    return {
        "directories": list(summary.get("directories", []))[:200],
        "files": list(summary.get("files", []))[:1000],
    }


def _atomic_json_write(path: Path, payload: dict[str, Any]) -> None:
    """Write cache JSON atomically to avoid partial files after cancellation."""
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass

