"""Low-token connectivity test; optional providers never block a usable setup."""
from __future__ import annotations

import os
import sys
from typing import Any

from openai import OpenAI

from config import FALLBACKS, ROUTES


def probe(route: Any, tool_call: bool = False) -> bool:
    key = os.environ.get(route.secret_name)
    if not key:
        print(f"SKIP | {route.provider} | {route.model} | secret {route.secret_name} is not configured")
        return False
    try:
        client = OpenAI(api_key=key, base_url=route.base_url, timeout=90.0, max_retries=0)
        if tool_call:
            response = client.chat.completions.create(
                model=route.model,
                messages=[
                    {"role": "system", "content": "Call the supplied tool exactly once."},
                    {"role": "user", "content": "Confirm that the coding tool interface is available."},
                ],
                tools=[{
                    "type": "function",
                    "function": {
                        "name": "confirm_tool",
                        "description": "Confirms tool calling is available.",
                        "parameters": {
                            "type": "object",
                            "properties": {"ready": {"type": "boolean"}},
                            "required": ["ready"],
                            "additionalProperties": False,
                        },
                    },
                }],
                tool_choice={"type": "function", "function": {"name": "confirm_tool"}},
                max_tokens=64,
            )
            calls = response.choices[0].message.tool_calls or []
            if not any(call.function.name == "confirm_tool" for call in calls):
                raise RuntimeError("Provider did not return the required tool call.")
        else:
            response = client.chat.completions.create(
                model=route.model,
                messages=[{"role": "user", "content": "Reply with the single word READY."}],
                max_tokens=32,
            )
            if not response.choices or not response.choices[0].message:
                raise RuntimeError("Provider returned no chat response.")
        usage = getattr(response, "usage", None)
        total = getattr(usage, "total_tokens", None) if usage else None
        print(f"PASS | {route.provider} | {route.model} | tokens={total if total is not None else 'not reported'}")
        return True
    except Exception as exc:
        message = str(exc)
        secret_value = os.environ.get(route.secret_name, "")
        if secret_value:
            message = message.replace(secret_value, "[REDACTED]")
        print(f"UNAVAILABLE | {route.provider} | {route.model} | {type(exc).__name__}: {message.replace(chr(10), ' ')[:400]}")
        return False


def main() -> int:
    routes = [ROUTES["coder"], ROUTES["planner"], ROUTES["architect"], ROUTES["code_reviewer"], OPENROUTER]
    seen = set()
    results = {}
    for route in routes:
        identity = (route.provider, route.model)
        if identity in seen:
            continue
        seen.add(identity)
        results[route.provider] = probe(route, tool_call=(route.provider == "xKiro"))

    # xKiro must be able to edit code with tool calls. At least one independent
    # planning/review provider must also respond. Other providers are standby.
    if not results.get("xKiro", False):
        print("Required coding route xKiro is unavailable.", file=sys.stderr)
        return 1
    if not any(results.get(name, False) for name in ("Gemini", "NVIDIA", "OpenRouter")):
        print("No planning/review provider is available.", file=sys.stderr)
        return 1
    print("\nConnectivity check passed: a coder and at least one reviewer/planner are available.")
    print("Unavailable optional providers remain on standby; no paid route is configured.")
    return 0


# Import the single shared OpenRouter free route without duplicating its config.
from config import OPENROUTER_FREE as OPENROUTER


if __name__ == "__main__":
    sys.exit(main())
