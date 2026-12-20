"""Approved model routes for the LINGUA LEARNING coding agent.

Only these exact model IDs are permitted. There is deliberately no paid fallback.
"""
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
        provider="APInex",
        base_url="https://api.apinex.bond/v1",
        model="free/gpt-6-luna",
        secret_name="APINEX_API_KEY",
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
        provider="APInex",
        base_url="https://api.apinex.bond/v1",
        model="free/deepseek-v4-pro-0813",
        secret_name="APINEX_API_KEY",
    ),
    "code_reviewer": ModelRoute(
        role="Independent correctness and security reviewer",
        provider="NVIDIA",
        base_url="https://integrate.api.nvidia.com/v1",
        model="moonshotai/kimi-k3.1-pro",
        secret_name="NVIDIA_API_KEY",
    ),
    "ux_reviewer": ModelRoute(
        role="UI, accessibility, and multimodal-capability reviewer",
        provider="NVIDIA",
        base_url="https://integrate.api.nvidia.com/v1",
        model="nvidia/nemotron-3.5-super-vl-120b-a12b",
        secret_name="NVIDIA_API_KEY",
    ),
}

MAX_CODER_TURNS = 12
MAX_REPAIR_ROUNDS = 1
MAX_FILE_BYTES = 120_000
MAX_REVIEW_DIFF_CHARS = 45_000
MAX_PROVIDER_TOKENS_PER_RUN = {
    "APInex": 60_000,
    "xKiro": 120_000,
    "NVIDIA": 60_000,
}

# Gemini is intentionally not assigned: none of the five selected models is
# served through the Gemini API. The GEMINI_API_KEY secret remains untouched.
