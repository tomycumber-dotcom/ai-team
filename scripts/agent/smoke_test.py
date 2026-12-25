"""Quota-aware, explicitly selected live preflight for tool-capable model routes."""
from __future__ import annotations

import json
import os
import sys
from collections import defaultdict
from typing import Any

from openai import OpenAI

from config import (
    available_model_routes, configured_model_routes, provider_secret_value,
    route_supports_work_type, rank_model_routes,
)


# Retry only transient provider-capacity/network failures. Authentication, model-name,
# schema, and permission errors remain immediate failures.
PREFLIGHT_RETRY_DELAYS = (5, 15, 30)
TRANSIENT_FAILURE_MARKERS = (
    "429", "408", "500", "502", "503", "504", "529",
    "RESOURCE_EXHAUSTED", "UNAVAILABLE", "DEADLINE_EXCEEDED",
    "TOO MANY REQUESTS", "RATE_LIMIT", "RATE-LIMITED",
    "TIMED OUT", "TIMEOUT", "CONNECTION RESET", "TEMPORARILY UNAVAILABLE",
)
NON_TOOL_MODEL_MARKERS = (
    "audio", "tts", "whisper", "orpheus", "voice", "transcribe",
    "embedding", "rerank", "guard", "safeguard", "pii", "decider",
)


def is_non_tool_model(model: str) -> bool:
    """Reject specialist model classes that cannot satisfy the tool-call contract."""
    name = str(model or "").casefold()
    return any(marker in name for marker in NON_TOOL_MODEL_MARKERS)


def route_is_preflight_eligible(route: Any) -> bool:
    """Check both declared capability and model class before any provider request."""
    return bool(getattr(route, "supports_tools", False)) and not is_non_tool_model(
        getattr(route, "model", "")
    )



def is_daily_quota_exhaustion(detail: str) -> bool:
    """Identify exhausted daily quotas, which cannot recover through short retries."""
    message = detail.upper()
    markers = (
        "DAILY QUOTA", "QUOTA EXCEEDED", "PER-DAY QUOTA", "PER DAY QUOTA",
        "REQUESTS PER DAY", "DAILY REQUEST LIMIT", "FREE_TIER_DAILY",
        "LIMIT: 0", "QUOTA LIMIT REACHED", "EXCEEDED YOUR CURRENT QUOTA",
        "FREE-MODELS-PER-DAY", "OPENROUTER_FREE_TIER", "X-RATELIMIT-REMAINING': '0",
    )
    return any(marker in message for marker in markers)


def is_transient_preflight_failure(detail: str) -> bool:
    message = detail.upper()
    return any(marker in message for marker in TRANSIENT_FAILURE_MARKERS)


def probe_with_retries(probe, *args, retry_delays=PREFLIGHT_RETRY_DELAYS):
    """Retry a failed live probe only when the provider reports a transient outage."""
    import time

    for attempt in range(len(retry_delays) + 1):
        ok, detail = probe(*args)
        if ok or is_daily_quota_exhaustion(detail) or not is_transient_preflight_failure(detail) or attempt == len(retry_delays):
            return ok, detail
        delay = retry_delays[attempt]
        print(f"PREFLIGHT RETRY | transient provider failure; retrying in {delay}s ({attempt + 1}/{len(retry_delays)}).")
        time.sleep(delay)
    raise AssertionError("unreachable")


def _redact(message: str, secret: str) -> str:
    return message.replace(secret, "[REDACTED]").replace("\\n", " ")[:400]


def probe_specialist(route: Any, secret: str) -> tuple[bool, str]:
    """Verify an OpenAI-compatible route can return the tool call required by agents."""
    try:
        client = OpenAI(api_key=secret, base_url=route.base_url, timeout=45.0, max_retries=0)
        response = client.chat.completions.create(
            model=route.model,
            messages=[
                {"role": "system", "content": "Call the supplied function exactly once."},
                {"role": "user", "content": "Confirm tool-call readiness."},
            ],
            tools=[{
                "type": "function",
                "function": {
                    "name": "confirm_tool",
                    "description": "Return a readiness confirmation.",
                    "parameters": {
                        "type": "object",
                        "properties": {"ready": {"type": "boolean"}},
                        "required": ["ready"],
                        "additionalProperties": False,
                    },
                },
            }],
            tool_choice={"type": "function", "function": {"name": "confirm_tool"}},
            max_tokens=16,
        )
        calls = response.choices[0].message.tool_calls or []
        if not any(call.function.name == "confirm_tool" for call in calls):
            return False, "Provider did not return the required confirm_tool call."
        usage = getattr(response, "usage", None)
        tokens = getattr(usage, "total_tokens", None) if usage else None
        return True, f"tool_call=PASS; tokens={tokens if tokens is not None else 'not reported'}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {_redact(str(exc), secret)}"


def probe_gemini_helium() -> tuple[bool, str]:
    """Verify the central Gemini Helium route can use function calling, not just chat."""
    secret = provider_secret_value("GEMINI_API_KEY")
    if not secret:
        return False, "GEMINI_API_KEY is not configured."
    try:
        from google import genai
        from google.genai import types

        declaration = types.FunctionDeclaration(
            name="confirm_supervisor_tool",
            description="Confirms Gemini Helium function-calling readiness.",
            parameters={
                "type": "OBJECT",
                "properties": {"ready": {"type": "BOOLEAN"}},
                "required": ["ready"],
            },
        )
        client = genai.Client(api_key=secret, http_options=types.HttpOptions(timeout=45000))
        response = client.models.generate_content(
            model=os.environ.get("GEMINI_MODEL", "gemini-helium"),
            contents="Call confirm_supervisor_tool exactly once with ready=true.",
            config=types.GenerateContentConfig(
                tools=[types.Tool(function_declarations=[declaration])],
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                max_output_tokens=16,
                temperature=0,
            ),
        )
        candidate = response.candidates[0].content if response.candidates else None
        calls = [part.function_call for part in (candidate.parts or []) if getattr(part, "function_call", None)] if candidate else []
        if not any(call.name == "confirm_supervisor_tool" for call in calls):
            return False, "Gemini Helium did not return the required supervisor function call."
        return True, "Gemini Helium API and function calling: PASS."
    except Exception as exc:
        return False, f"{type(exc).__name__}: {_redact(str(exc), secret)}"


def _rank_supervisor_routes(route_ids: list[str], routes: dict[str, Any]) -> list[str]:
    """Rank every healthy tool-capable route; task-fit tags are preferences, never gates."""
    weights = {
        "planning": 1000, "architecture": 850, "reasoning": 700,
        "structured_output": 550,
    }
    def priority(route_id: str):
        route = routes[route_id]
        capabilities = {str(value).lower() for value in route.capabilities}
        task_types = {str(value).lower() for value in route.task_types}
        fit = sum(weight for label, weight in weights.items()
                  if label in capabilities or label in task_types)
        planning_fit = 1 if {"planning", "reasoning", "tool_calling"}.issubset(capabilities) else 0
        rank_score = dict(rank_model_routes("planning", {route_id: route})).get(route_id, 0)
        context = int(route.context_window or 0)
        return (-planning_fit, -fit, -rank_score, -context, route_id)
    eligible = [route_id for route_id in route_ids
                if route_id in routes and routes[route_id].supports_tools]
    return sorted(set(eligible), key=priority)


def main(preflight_mode: str | None = None) -> int:
    """Run only the explicitly selected preflight scope; skip mode is fully offline."""
    mode = (preflight_mode or os.environ.get("PREFLIGHT_MODE", "full")).strip().lower()
    if mode not in {"skip", "minimal", "full"}:
        print("Invalid PREFLIGHT_MODE; expected skip, minimal, or full.", file=sys.stderr)
        return 2
    if mode == "skip":
        print("PREFLIGHT SKIPPED | offline mode selected; zero provider requests made.")
        return 0

    gemini_model = os.environ.get("GEMINI_MODEL", "gemini-helium")
    if is_non_tool_model(gemini_model):
        gemini_ok, gemini_detail = False, f"SKIP | non-tool model class: {gemini_model}"
    else:
        gemini_ok, gemini_detail = probe_with_retries(probe_gemini_helium)
    print(("PASS" if gemini_ok else "UNAVAILABLE") + " | OPTIONAL_CENTRAL_ROUTE | gemini-helium | " + gemini_detail)

    configured = configured_model_routes()
    if not os.environ.get("MODEL_ROUTES_JSON", "").strip() and not any(
        os.environ.get(name, "").strip()
        for name in (
            "GEMINI_MODELS", "NVIDIA_MODELS", "OPENROUTER_MODELS",
            "XKIRO_QWEN3_CODE_PLUS",
        )
    ):
        print("CONFIG INFO | No provider model-list variables are set; built-in routes remain available.")

    # Minimal mode avoids catalogue discovery and probes only one ranked specialist route.
    all_routes = available_model_routes(discover=(mode == "full"))
    discovered_ids = [route_id for route_id in all_routes if route_id not in configured]
    selected_ids = list(configured)
    if mode == "full":
        discovered_limit = max(0, min(int(os.environ.get("MODEL_PREFLIGHT_DISCOVERED_LIMIT", "8")), 20))
        selected_ids.extend(discovered_ids[:discovered_limit])

    eligible_ids: list[str] = []
    for route_id in selected_ids:
        route = all_routes.get(route_id)
        if route is None:
            continue
        if not route_is_preflight_eligible(route):
            print(f"SKIP | {route_id} | {route.provider}/{route.model} | non-tool model class or supports_tools=false")
            continue
        if not provider_secret_value(route.secret_name):
            print(f"SKIP | {route_id} | {route.provider}/{route.model} | credential {route.secret_name} is unavailable")
            continue
        eligible_ids.append(route_id)

    if mode == "minimal":
        eligible_ids = _rank_supervisor_routes(eligible_ids, all_routes)[:1]

    aliases: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    for route_id in eligible_ids:
        route = all_routes[route_id]
        identity = (
            route.provider.casefold(), route.model, route.base_url, route.secret_name
        )
        aliases[identity].append(route_id)

    healthy: list[str] = []
    failures = 0
    exhausted_providers: set[str] = set()
    if not gemini_ok and is_daily_quota_exhaustion(gemini_detail):
        exhausted_providers.add("gemini")

    for identity, route_ids in aliases.items():
        route = all_routes[route_ids[0]]
        provider_key = route.provider.casefold()
        if provider_key in exhausted_providers:
            detail = "Skipped after daily 429 quota exhaustion for this provider during the current run."
            for route_id in route_ids:
                print(f"SKIP | {route_id} | {route.provider}/{route.model} | {detail}")
            failures += len(route_ids)
            continue

        secret = provider_secret_value(route.secret_name)
        ok, detail = probe_with_retries(probe_specialist, route, secret)
        for route_id in route_ids:
            print(("PASS" if ok else "UNAVAILABLE") + f" | {route_id} | {route.provider}/{route.model} | {detail}")
            if ok:
                healthy.append(route_id)
        if not ok:
            failures += len(route_ids)
            if is_daily_quota_exhaustion(detail):
                exhausted_providers.add(provider_key)

    # Persist route IDs only; credentials are never written to workflow outputs.
    github_env = os.environ.get("GITHUB_ENV", "").strip()
    healthy_ids = sorted(set(healthy))
    fallback_route_ids = _rank_supervisor_routes(healthy_ids, all_routes)
    if github_env:
        with open(github_env, "a", encoding="utf-8") as handle:
            handle.write("MODEL_ROUTE_HEALTH_JSON=" + json.dumps(healthy_ids) + "\\n")
            handle.write("GEMINI_HELIUM_PREFLIGHT_OK=" + ("true" if gemini_ok else "false") + "\\n")
            handle.write("SUPERVISOR_FALLBACK_ROUTE_IDS=" + json.dumps(fallback_route_ids) + "\\n")
            if fallback_route_ids:
                handle.write("SUPERVISOR_FALLBACK_ROUTE_ID=" + fallback_route_ids[0] + "\\n")

    print(f"\\nPREFLIGHT SUMMARY | mode={mode} | Gemini Helium={'PASS' if gemini_ok else 'UNAVAILABLE'} | healthy_tool_routes={len(healthy_ids)} | supervisor_routes={json.dumps(fallback_route_ids)} | unavailable_routes={failures}")
    if not fallback_route_ids:
        print("No credentialed route passed live tool-call verification; no supervisor route is available.", file=sys.stderr)
        return 1
    if not gemini_ok:
        print(f"SUPERVISOR FALLBACK POOL SELECTED | {json.dumps(fallback_route_ids)} | Gemini Helium is optional")
    print("Live model preflight passed. All healthy tool-capable routes remain eligible for dynamic selection.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
