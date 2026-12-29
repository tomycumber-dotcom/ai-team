"""Render a local, offline model-health dashboard from provider_health_cache.json."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _status(row: dict[str, Any]) -> str:
    if bool(row.get("quarantined")):
        return "quarantined"
    value = str(row.get("status", "unused")).strip().lower()
    if "cool" in value or "backoff" in value:
        return "cooling"
    if value in {"healthy", "success", "available", "ok"}:
        return "healthy"
    if value in {"cooldown", "cooling", "backoff"}:
        return "cooling"
    if value == "error":
        return "error"
    if int(row.get("attempts", 0) or 0) > 0 and int(row.get("successes", 0) or 0) > 0:
        return "healthy"
    return value or "unused"


def build_dashboard(payload: dict[str, Any], *, now: datetime | None = None) -> str:
    """Build Markdown from local cache data only; no network or provider access."""
    rows = payload.get("routes", [])
    if not isinstance(rows, list):
        raise ValueError("provider health cache 'routes' must be a list")
    normalized = [row for row in rows if isinstance(row, dict)]
    updated = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    statuses = [_status(row) for row in normalized]
    healthy = sum(status == "healthy" for status in statuses)
    cooling_or_quarantined = sum(status in {"cooling", "quarantined"} for status in statuses)
    tier3 = sum(int(row.get("quality_tier", 2) or 2) >= 3 for row in normalized)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in normalized:
        grouped.setdefault(str(row.get("provider") or "Unknown"), []).append(row)
    lines = [
        "# Model Health Dashboard",
        "",
        f"- **Updated (UTC):** {updated.strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- **Routes:** {len(normalized)}",
        f"- **Healthy:** {healthy}",
        f"- **Cooling or quarantined:** {cooling_or_quarantined}",
        f"- **Tier 3 protected routes:** {tier3}",
        "",
        "> Usage figures are local cache estimates, not live billing data. This dashboard performs no network or model/API calls.",
        "",
        "| Route | Provider | Tier | Status | Last Run | Today (UTC) | Month (UTC) | Notes |",
        "|---|---|---:|---|---|---:|---:|---|",
    ]
    for provider in sorted(grouped, key=str.casefold):
        for row in sorted(grouped[provider], key=lambda item: str(item.get("route_id", "")).casefold()):
            route_id = str(row.get("route_id") or row.get("model") or "unknown").replace("|", "\\|")
            tier = int(row.get("quality_tier", 2) or 2)
            status = _status(row)
            last_run = str(row.get("last_updated_utc") or "—").replace("|", "\\|")
            today = f"{int(row.get('requests_day', 0) or 0)} req / {int(row.get('tokens_day', 0) or 0)} tok"
            month = f"{int(row.get('requests_month', 0) or 0)} req / {int(row.get('tokens_month', 0) or 0)} tok"
            notes = str(row.get("quarantine_reason") or row.get("last_error") or "—")
            notes = notes.replace("|", "\\|").replace("\n", " ")[:180]
            lines.append(f"| {route_id} | {provider} | {tier} | {status} | {last_run} | {today} | {month} | {notes} |")
    if not normalized:
        lines.append("| — | — | — | no cache data | — | 0 | 0 | Cache has no route records yet. |")
    return "\n".join(lines) + "\n"


def render_dashboard(cache_path: str | Path, output_path: str | Path) -> Path:
    """Read the local JSON cache and atomically write the Markdown dashboard."""
    source = Path(cache_path)
    payload: dict[str, Any] = {"routes": []}
    if source.is_file():
        loaded = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError("provider health cache must contain a JSON object")
        payload = loaded
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    content = build_dashboard(payload)
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(output)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", default="/tmp/ai-team-cache/provider_health_cache.json")
    parser.add_argument("--output", default="MODEL_HEALTH_DASHBOARD.md")
    args = parser.parse_args()
    render_dashboard(args.cache, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
