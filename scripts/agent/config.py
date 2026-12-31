"""Extensible model registry for the LINGUA LEARNING engineering agents.

Built-in routes keep the repository usable out of the box. Additional OpenAI-compatible
providers can be registered through MODEL_ROUTES_JSON; OpenRouter's free catalogue can
also be discovered at runtime when its API key is available.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from model_classification import classify_model


@dataclass(frozen=True)
class ModelRoute:
    role: str
    provider: str
    base_url: str
    model: str
    secret_name: str
    capabilities: tuple[str, ...] = ()
    task_types: tuple[str, ...] = ()
    context_window: int | None = None
    supports_tools: bool = True
    quality_tier: int = 2
    token_budget: int = 60_000
    request_budget: int = 20


DEPRECATED_MODEL_IDS = frozenset({
    "@cf/deepseek-ai/deepseek-v4-pro-0813",
    "@cf/moonshotai/kimi-k2.7-code",
})


ROUTES = {
    "planner": ModelRoute(
        role="Task planner and acceptance-criteria writer",
        provider="Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        model="gemini-3.8-flash",
        secret_name="GEMINI_API_KEY",
        capabilities=("planning", "reasoning", "tool_calling", "structured_output"),
        task_types=("planning", "inspection", "research"),
    ),
    "coder": ModelRoute(
        role="Primary coding agent and file editor",
        provider="xKiro",
        base_url="https://api.xkiro.com/v1",
        model="qwen/qwen3-coder-plus:free",
        secret_name="XKIRO_API_KEY",
        capabilities=("coding", "code_generation", "reasoning", "tool_calling", "testing", "test_analysis", "code_execution"),
        task_types=("implementation", "documentation", "testing"),
    ),
    "architect": ModelRoute(
        role="Architecture and implementation reviewer",
        provider="NVIDIA",
        base_url="https://integrate.api.nvidia.com/v1",
        model="nvidia/nemotron-3.5-super-vl-120b-a12b",
        secret_name="NVIDIA_API_KEY",
        capabilities=("architecture", "reasoning", "code_review", "security_review", "image_input", "tool_calling"),
        task_types=("architecture", "review", "security_audit", "visual_analysis"),
    ),
    "code_reviewer": ModelRoute(
        role="Independent correctness and security reviewer",
        provider="Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        model="gemini-3.8-flash",
        secret_name="GEMINI_API_KEY",
        capabilities=("reasoning", "code_review", "security_review", "tool_calling", "structured_output"),
        task_types=("review", "security_audit", "testing"),
    ),
    "ux_reviewer": ModelRoute(
        role="UI, accessibility, and multimodal-capability reviewer",
        provider="NVIDIA",
        base_url="https://integrate.api.nvidia.com/v1",
        model="nvidia/nemotron-3.5-super-vl-120b-a12b",
        secret_name="NVIDIA_API_KEY",
        capabilities=("reasoning", "image_input", "tool_calling"),
        task_types=("visual_analysis", "multimodal_analysis", "review"),
    ),
}

OPENROUTER_FREE = ModelRoute(
    role="OpenRouter free model",
    provider="OpenRouter",
    base_url="https://openrouter.ai/api/v1",
    model="openrouter/free",
    secret_name="OPENROUTER_API_KEY",
    capabilities=("tool_calling",),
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
MAX_TASK_CHARS = 24_000


def _route_from_record(route_id: str, record: dict[str, Any]) -> ModelRoute:
    required = ("provider", "base_url", "model", "secret_name")
    missing = [key for key in required if not isinstance(record.get(key), str) or not record[key].strip()]
    if missing:
        raise ValueError(f"Model route {route_id!r} is missing: {', '.join(missing)}")
    secret_name = record["secret_name"].strip()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*_API_KEY", secret_name):
        raise ValueError(
            f"Model route {route_id!r} secret_name must be a dedicated *_API_KEY variable."
        )
    capabilities = record.get("capabilities", [])
    task_types = record.get("task_types", [])
    if not isinstance(capabilities, list) or not all(isinstance(item, str) and item.strip() for item in capabilities):
        raise ValueError(f"Model route {route_id!r} capabilities must be a list of non-empty strings.")
    if not isinstance(task_types, list) or not all(isinstance(item, str) and item.strip() for item in task_types):
        raise ValueError(f"Model route {route_id!r} task_types must be a list of non-empty strings.")
    supports_tools = record.get("supports_tools", True)
    if not isinstance(supports_tools, bool):
        raise ValueError(f"Model route {route_id!r} supports_tools must be a boolean.")
    context_window = record.get("context_window")
    if context_window is not None and (not isinstance(context_window, int) or isinstance(context_window, bool) or context_window <= 0):
        raise ValueError(f"Model route {route_id!r} context_window must be a positive integer.")
    classified_tools, class_tags = _model_class(record["model"])
    return ModelRoute(
        role=str(record.get("role") or route_id),
        provider=record["provider"].strip(),
        base_url=record["base_url"].strip().rstrip("/"),
        model=record["model"].strip(),
        secret_name=secret_name,
        capabilities=tuple(dict.fromkeys([*(item.strip().lower() for item in capabilities), *class_tags])),
        task_types=tuple(dict.fromkeys(item.strip().lower() for item in task_types)),
        context_window=context_window,
        supports_tools=supports_tools and classified_tools,
        quality_tier=int(record.get("quality_tier", _quality_tier(record["model"]))),
        token_budget=int(record.get("token_budget", 60_000)),
        request_budget=int(record.get("request_budget", 20)),
    )


def _split_model_list(raw: str, variable_name: str) -> list[str]:
    """Parse a comma/newline-separated Actions variable while preserving model IDs."""
    invisible = str.maketrans("", "", "\u200b\u200c\u200d\ufeff")
    values = [item.translate(invisible).strip() for item in re.split(r"[,;\r\n]+", raw) if item.translate(invisible).strip()]
    unique = list(dict.fromkeys(values))
    if len(unique) != len(values):
        logging.warning("%s contains duplicate model IDs; duplicates were removed in order.", variable_name)
    return unique


# Compatibility alias; classification logic lives in model_classification.py.
_model_class = classify_model

def _quality_tier(model: str) -> int:
    key = model.casefold()
    if any(x in key for x in ("max", "pro", "ultra", "120b", "397b", "550b", "70b", "4-hydrogen", "6.2-astra", "6-luna", "claude", "grok", "kimi")):
        return 3
    if any(x in key for x in ("flash", "20b", "26b", "27b", "30b", "31b", "32b", "35b", "plus")):
        return 2
    if any(x in key for x in ("weak", "mini", "nano", "lite", "small", "1.7b", "4b", "8b", "9b")):
        return 1
    return 2

def _environment_route_profile(provider: str, model: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Assign conservative task-fit metadata to explicitly configured provider models.

    These profiles guide routing only; every route still must pass live function-calling preflight.
    """
    provider_key = provider.casefold()
    model_key = model.casefold()
    planner = (
        ("planning", "reasoning", "tool_calling", "structured_output"),
        ("planning", "inspection", "research"),
    )
    coder = (
        ("coding", "code_generation", "reasoning", "tool_calling", "testing", "test_analysis", "code_execution"),
        ("implementation", "documentation", "testing"),
    )
    reviewer = (
        ("reasoning", "code_review", "security_review", "tool_calling", "structured_output"),
        ("review", "security_audit", "testing"),
    )
    architect = (
        ("architecture", "reasoning", "code_review", "security_review", "tool_calling", "structured_output"),
        ("architecture", "review", "security_audit", "inspection"),
    )
    if provider_key == "xkiro":
        return coder
    if provider_key == "gemini":
        if "hydrogen" in model_key:
            return architect
        if "3.8" in model_key or "3.6" in model_key:
            return reviewer
        return planner
    if provider_key == "nvidia":
        if "super-vl" in model_key:
            return architect
        return coder
    # General OpenAI-compatible providers receive conservative general-purpose profiles.
    return planner


def _environment_provider_routes() -> dict[str, ModelRoute]:
    """Build provider routes from repository Actions variables on every workflow run."""
    providers = (
        ("Explabs", "EXPLABS_BASE_URL", "EXPLABS_MODELS", "EXPLABS_API_KEY"),
        ("FreeModelIn", "FREEMODELIN_BASE_URL", "FREEMODELIN_MODELS", "FREEMODELIN_API_KEY"),
        ("Gemini", "GEMINI_BASE_URL", "GEMINI_MODELS", "GEMINI_API_KEY"),
        ("Groq", "GROQ_BASE_URL", "GROQ_MODELS", "GROQ_API_KEY"),
        ("NVIDIA", "NVIDIA_BASE_URL", "NVIDIA_MODELS", "NVIDIA_API_KEY"),
        ("OpenRouter", "OPENROUTER_BASE_URL", "OPENROUTER_MODELS", "OPENROUTER_API_KEY"),
        ("xKiro", "XKIRO_BASE_URL", "XKIRO_MODELS", "XKIRO_API_KEY"),
        # Phase 14 providers are fully optional: all three dedicated env values
        # must be present before any route is registered.
        ("Agnes", "AGNES_BASE_URL", "AGNES_MODELS", "AGNES_API_KEY", True),
        ("Clod", "CLOD_BASE_URL", "CLOD_MODELS", "CLOD_API_KEY", True),
        ("Cloudflare_AI", "CLOUDFLARE_AI_BASE_URL", "CLOUDFLARE_AI_MODELS", "CLOUDFLARE_AI_API_KEY", True),
        ("Gonka", "GONKA_BASE_URL", "GONKA_MODELS", "GONKA_API_KEY", True),
        ("SambaNova", "SAMBANOVA_BASE_URL", "SAMBANOVA_MODELS", "SAMBANOVA_API_KEY", True),
    )
    routes: dict[str, ModelRoute] = {}
    for provider_entry in providers:
        provider, base_name, models_name, secret_name = provider_entry[:4]
        optional_provider = len(provider_entry) > 4 and provider_entry[4]
        base_url = os.environ.get(base_name, "").strip()
        raw_models = os.environ.get(models_name or "", "").strip()
        api_key_configured = bool(os.environ.get(secret_name, "").strip())
        models_variable = models_name or ""
        if optional_provider and (not api_key_configured or not base_url or not raw_models):
            continue
        if provider == "xKiro" and not raw_models:
            raw_models = os.environ.get("XKIRO_QWEN3_CODE_PLUS", "").strip()
            models_variable = "XKIRO_MODELS or XKIRO_QWEN3_CODE_PLUS"
        if not base_url and not raw_models:
            continue
        if not base_url or not raw_models:
            raise ValueError(
                f"{base_name} and {models_variable} must both be configured for {provider} routes."
            )
        if not base_url.startswith("https://"):
            raise ValueError(f"{base_name} must use an HTTPS URL.")
        models = _split_model_list(raw_models, models_variable)
        models = [model for model in models if model not in DEPRECATED_MODEL_IDS]
        if not models:
            continue
        for model in models:
            route_id = f"env:{provider.lower()}:{model}"
            supports_tools, class_tags = _model_class(model)
            capabilities, task_types = _environment_route_profile(provider, model)
            capabilities = tuple(dict.fromkeys((*capabilities, *class_tags)))
            routes[route_id] = ModelRoute(
                role=f"{provider} configured specialist ({model})",
                provider=provider,
                base_url=base_url.rstrip("/"),
                model=model,
                secret_name=secret_name,
                capabilities=capabilities,
                task_types=task_types,
                supports_tools=supports_tools,
                quality_tier=_quality_tier(model),
            )
    return routes


def configured_model_routes() -> dict[str, ModelRoute]:
    """Load extra OpenAI-compatible routes without changing Python source."""
    routes = dict(ROUTES)
    environment_routes = _environment_provider_routes()
    configured_providers = {route.provider.casefold() for route in environment_routes.values()}
    # Explicit provider model lists are authoritative; removed IDs are not left selectable.
    routes = {
        route_id: route for route_id, route in routes.items()
        if route.provider.casefold() not in configured_providers
    }
    routes.update(environment_routes)
    raw = os.environ.get("MODEL_ROUTES_JSON", "").strip()
    if raw:
        payload = json.loads(raw)
        if isinstance(payload, list):
            records = {str(item.get("id", "")): item for item in payload if isinstance(item, dict)}
        elif isinstance(payload, dict):
            records = payload
        else:
            raise ValueError("MODEL_ROUTES_JSON must be an object or array.")
        for route_id, record in records.items():
            if not isinstance(route_id, str) or not route_id.strip() or not isinstance(record, dict):
                raise ValueError("Each custom model route needs a non-empty ID and object definition.")
            if route_id in routes:
                raise ValueError(f"Custom model route cannot overwrite built-in route {route_id!r}.")
            if isinstance(record.get("model"), str) and record["model"].strip() in DEPRECATED_MODEL_IDS:
                continue
            routes[route_id] = _route_from_record(route_id, record)
    return routes


def provider_secret_value(secret_name: str) -> str:
    """Resolve only dedicated provider API-key variables; never general workflow secrets."""
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*_API_KEY", secret_name):
        raise ValueError("Provider credentials must use a dedicated *_API_KEY variable name.")
    direct = os.environ.get(secret_name, "").strip()
    if direct:
        return direct
    raw = os.environ.get("MODEL_PROVIDER_KEYS_JSON", "").strip()
    if not raw:
        return ""
    try:
        values = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("MODEL_PROVIDER_KEYS_JSON must contain a valid JSON object.") from exc
    if not isinstance(values, dict):
        raise ValueError("MODEL_PROVIDER_KEYS_JSON must contain a JSON object.")
    value = values.get(secret_name, "")
    return value.strip() if isinstance(value, str) else ""


def discover_openrouter_free_routes(*, timeout: float = 12.0, limit: int = 80) -> dict[str, ModelRoute]:
    """Discover currently listed free OpenRouter models; never makes a model mandatory."""
    api_key = provider_secret_value("OPENROUTER_API_KEY")
    if not api_key or os.environ.get("OPENROUTER_DISCOVER_MODELS", "true").lower() in {"0", "false", "no"}:
        return {}
    request = urllib.request.Request(
        "https://openrouter.ai/api/v1/models",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return {}
    discovered: dict[str, ModelRoute] = {}
    for item in payload.get("data", []) if isinstance(payload, dict) else []:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        pricing = item.get("pricing") or {}
        is_free = item["id"].endswith(":free") or (
            isinstance(pricing, dict)
            and str(pricing.get("prompt", "")) in {"0", "0.0"}
            and str(pricing.get("completion", "")) in {"0", "0.0"}
        )
        if not is_free:
            continue
        supported = item.get("supported_parameters")
        # Delegated agents rely on function calling. Unknown capability metadata is
        # not evidence of tool support, so do not expose such a model as a route.
        if not isinstance(supported, list) or not ({"tools", "tool_choice", "function_calling"} & set(supported)):
            continue
        model_id = item["id"]
        route_id = "openrouter/" + model_id
        capabilities = ["tool_calling"]
        if "response_format" in supported:
            capabilities.append("structured_output")
        if "reasoning" in supported:
            capabilities.append("reasoning")
        architecture = item.get("architecture") or {}
        modalities = architecture.get("input_modalities", []) if isinstance(architecture, dict) else []
        if isinstance(modalities, list):
            if "image" in modalities:
                capabilities.append("image_input")
            if "audio" in modalities:
                capabilities.append("audio_input")
        context_window = item.get("context_length")
        raw_task_types = item.get("task_types", [])
        task_types = raw_task_types if isinstance(raw_task_types, list) else []
        discovered[route_id] = ModelRoute(
            role=str(item.get("name") or model_id),
            provider="OpenRouter",
            base_url="https://openrouter.ai/api/v1",
            model=model_id,
            secret_name="OPENROUTER_API_KEY",
            capabilities=tuple(capabilities),
            task_types=tuple(str(value).lower() for value in task_types if isinstance(value, str)),
            context_window=context_window if isinstance(context_window, int) and context_window > 0 else None,
            supports_tools=classify_model(model_id)[0],
        )
        if len(discovered) >= limit:
            break
    return discovered


def available_model_routes(*, discover: bool = True) -> dict[str, ModelRoute]:
    """Return built-in, user-configured, and optionally discovered model routes."""
    routes = configured_model_routes()
    if discover:
        routes.update(discover_openrouter_free_routes())
    return routes


def available_executable_model_routes(*, discover: bool = True) -> dict[str, ModelRoute]:
    """Expose credentialed tool-capable routes, restricted to routes that passed live preflight when supplied."""
    routes = available_model_routes(discover=discover)
    health_raw = os.environ.get("MODEL_ROUTE_HEALTH_JSON", "").strip()
    healthy_ids: set[str] | None = None
    if health_raw:
        try:
            health_payload = json.loads(health_raw)
        except json.JSONDecodeError as exc:
            raise ValueError("MODEL_ROUTE_HEALTH_JSON must contain a JSON array of healthy route IDs.") from exc
        if not isinstance(health_payload, list) or not all(isinstance(item, str) and item for item in health_payload):
            raise ValueError("MODEL_ROUTE_HEALTH_JSON must contain a JSON array of non-empty route IDs.")
        healthy_ids = set(health_payload)
    return {
        route_id: route
        for route_id, route in routes.items()
        if route.supports_tools
        and provider_secret_value(route.secret_name)
        and (healthy_ids is None or route_id in healthy_ids)
    }


WORK_TYPE_CAPABILITIES = {
    "implementation": {"coding", "code_generation", "tool_calling"},
    "documentation": {"code_generation", "reasoning", "tool_calling"},
    "review": {"code_review", "reasoning", "security_review", "tool_calling"},
    "testing": {"testing", "test_analysis", "code_execution", "tool_calling"},
    "inspection": {"analysis", "reasoning", "tool_calling"},
    "research": {"analysis", "reasoning", "tool_calling"},
    "planning": {"planning", "reasoning", "tool_calling"},
    "visual_analysis": {"image_input", "reasoning", "tool_calling"},
    "multimodal_analysis": {"image_input", "audio_input", "reasoning", "tool_calling"},
    "data_analysis": {"data_analysis", "reasoning", "tool_calling"},
    "architecture": {"architecture", "reasoning", "tool_calling"},
    "security_audit": {"security_review", "code_review", "reasoning", "tool_calling"},
    "operations": {"operations", "tool_calling"},
    "release": {"release_management", "tool_calling"},
}


def route_supports_work_type(route: ModelRoute, work_type: str) -> bool:
    """Fail closed unless a route supports tools and every declared task capability."""
    task = work_type.strip().lower()
    required = WORK_TYPE_CAPABILITIES.get(task, {"tool_calling"})
    capabilities = set(route.capabilities)
    if not route.supports_tools or not required.issubset(capabilities):
        return False
    if route.task_types and task not in route.task_types:
        return False
    return True


def rank_model_routes(work_type: str, routes: dict[str, ModelRoute]) -> list[tuple[str, int]]:
    """Rank executable routes by declared task fit and capabilities, without fixed role bindings."""
    task = work_type.strip().lower()
    required = WORK_TYPE_CAPABILITIES.get(task, {"tool_calling"})
    ranked = []
    for route_id, route in routes.items():
        capabilities = set(route.capabilities)
        score = len(capabilities & required) * 10
        if task in route.task_types:
            score += 100
        if "tool_calling" in capabilities:
            score += 5
        ranked.append((route_id, score))
    return sorted(ranked, key=lambda item: (-item[1], item[0]))


def validate_task_length(task: str, label: str = "Task input") -> None:
    if len(task) > MAX_TASK_CHARS:
        raise ValueError(f"{label} exceeds the {MAX_TASK_CHARS:,}-character limit.")
