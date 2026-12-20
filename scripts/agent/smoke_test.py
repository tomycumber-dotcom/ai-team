"""Low-token connectivity and tool-call smoke test for all approved models."""
from __future__ import annotations

import os
import sys
from typing import Any

from openai import OpenAI

from config import ROUTES


def client_for(route: Any) -> OpenAI:
    key = os.environ.get(route.secret_name)
    if not key:
        raise RuntimeError(f"Missing required GitHub Actions secret: {route.secret_name}")
    return OpenAI(api_key=key, base_url=route.base_url, timeout=90.0, max_retries=0)


def main() -> int:
    failures = []
    for key in ("planner", "coder", "architect", "code_reviewer", "ux_reviewer"):
        route = ROUTES[key]
        try:
            client = client_for(route)
            if key == "coder":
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
                    raise RuntimeError("The provider responded but did not return the required tool call.")
            else:
                response = client.chat.completions.create(
                    model=route.model,
                    messages=[{
                        "role": "user",
                        "content": "Reply with the single word READY. This is a connectivity test.",
                    }],
                    max_tokens=32,
                )
                if not response.choices or not response.choices[0].message:
                    raise RuntimeError("The provider returned no chat response.")
            usage = getattr(response, "usage", None)
            total = getattr(usage, "total_tokens", None) if usage else None
            print(f"PASS | {route.provider} | {route.model} | tokens={total if total is not None else 'not reported'}")
        except Exception as exc:
            message = str(exc)
            for secret_name in ("APINEX_API_KEY", "XKIRO_API_KEY", "NVIDIA_API_KEY"):
                secret_value = os.environ.get(secret_name, "")
                if secret_value:
                    message = message.replace(secret_value, "[REDACTED]")
            message = message.replace("\n", " ")[:500]
            print(f"FAIL | {route.provider} | {route.model} | {type(exc).__name__}: {message}")
            failures.append(route.model)

    if failures:
        print("\nConnectivity test failed for: " + ", ".join(failures), file=sys.stderr)
        print("No alternate or paid model was used.", file=sys.stderr)
        return 1
    print("\nAll five configured model routes responded successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
