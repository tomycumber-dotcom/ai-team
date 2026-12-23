"""Free-only model routes for the LINGUA LEARNING coding agent."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelRoute:
    role: str
    provider: str
    base_url: str
    model: str
    secret_name: str


ROUTES = {
    "planner": ModelRoute(
        role="Task planner and acceptance-criteria writer",
        provider="Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        model="gemini-3.8-flash",
        secret_name="GEMINI_API_KEY",
    ),
    "coder": ModelRoute(
        role="Primary coding agent and file editor",
        provider="xKiro",
        base_url="https://api.xkiro.com/v1",
        model="qwen/qwen3-coder-plus:free",
        secret_name="XKIRO_API_KEY",
    ),
    "architect": ModelRoute(
        role="Architecture and implementation reviewer",
        provider="NVIDIA",
        base_url="https://integrate.api.nvidia.com/v1",
        model="nvidia/nemotron-3.5-super-vl-120b-a12b",
        secret_name="NVIDIA_API_KEY",
    ),
    "code_reviewer": ModelRoute(
        role="Independent correctness and security reviewer",
        provider="Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        model="gemini-3.8-flash",
        secret_name="GEMINI_API_KEY",
    ),
    "ux_reviewer": ModelRoute(
        role="UI, accessibility, and multimodal-capability reviewer",
        provider="NVIDIA",
        base_url="https://integrate.api.nvidia.com/v1",
        model="nvidia/nemotron-3.5-super-vl-120b-a12b",
        secret_name="NVIDIA_API_KEY",
    ),
}

# Ordered, free-only fallbacks. The agent tries these only when a primary route
# is unavailable, rate-limited, or returns an API error.
OPENROUTER_FREE = ModelRoute(
    role="Free-model fallback",
    provider="OpenRouter",
    base_url="https://openrouter.ai/api/v1",
    model="openrouter/free",
    secret_name="OPENROUTER_API_KEY",
)
FALLBACKS = {
    "planner": (OPENROUTER_FREE, ROUTES["architect"]),
    "architect": (ROUTES["code_reviewer"], OPENROUTER_FREE),
    "code_reviewer": (OPENROUTER_FREE, ROUTES["architect"]),
    "ux_reviewer": (OPENROUTER_FREE, ROUTES["code_reviewer"]),
}

MAX_CODER_TURNS = 12
MAX_REPAIR_ROUNDS = 1
MAX_FILE_BYTES = 120_000
MAX_REVIEW_DIFF_CHARS = 45_000
MAX_PROVIDER_TOKENS_PER_RUN = {
    "Gemini": 60_000,
    "xKiro": 120_000,
    "NVIDIA": 60_000,
    "OpenRouter": 60_000,
}


# Shared limit for manually dispatched tasks. Keep this high enough for full audits,
# while bounding prompt size before provider calls and specialist delegation.
MAX_TASK_CHARS = 24_000


def validate_task_length(task: str, label: str = "Task input") -> None:
    if len(task) > MAX_TASK_CHARS:
        raise ValueError(f"{label} exceeds the {MAX_TASK_CHARS:,}-character limit.")
