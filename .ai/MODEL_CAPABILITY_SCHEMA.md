# Model & Quota Schema

## Primary provider configuration

Configure each provider independently in GitHub Actions settings. Use one Secret and two Variables per provider:

| Provider | Secret | Variables |
|---|---|---|
| Explabs | `EXPLABS_API_KEY` | `EXPLABS_BASE_URL`, `EXPLABS_MODELS` |
| FreeModelIn | `FREEMODELIN_API_KEY` | `FREEMODELIN_BASE_URL`, `FREEMODELIN_MODELS` |
| Gemini | `GEMINI_API_KEY` | `GEMINI_BASE_URL`, `GEMINI_MODELS` |
| Groq | `GROQ_API_KEY` | `GROQ_BASE_URL`, `GROQ_MODELS` |
| NVIDIA | `NVIDIA_API_KEY` | `NVIDIA_BASE_URL`, `NVIDIA_MODELS` |
| OpenRouter | `OPENROUTER_API_KEY` | `OPENROUTER_BASE_URL`, `OPENROUTER_MODELS` |
| xKiro | `XKIRO_API_KEY` | `XKIRO_BASE_URL`, `XKIRO_MODELS` |

`XKIRO_QWEN3_CODE_PLUS` remains an optional legacy fallback when `XKIRO_MODELS` is unset. Model lists accept comma, semicolon, or newline separators; duplicate IDs are removed while preserving their first occurrence.

Each configured endpoint must use HTTPS and expose an OpenAI-compatible API. Tool-driven supervisor, coding, review, and testing routes require explicit tool-calling capability. Embedding, reranking, audio, speech, guard, safeguard, PII, and decider models are classified as non-tool routes and excluded from orchestration.

## Optional advanced overrides

- `MODEL_ROUTES_JSON`: optional explicit route records. Per-route `quality_tier` (1–3), `token_budget`, and `request_budget` override heuristics.
- `MODEL_PROVIDER_KEYS_JSON`: optional compatibility map for provider API-key names. Dedicated per-provider secrets remain the primary contract.

Example route record:

```json
{
  "custom-coder": {
    "provider": "Custom",
    "base_url": "https://models.example/v1",
    "model": "vendor/model-id",
    "secret_name": "CUSTOM_API_KEY",
    "quality_tier": 2,
    "token_budget": 60000,
    "request_budget": 20,
    "capabilities": ["coding", "reasoning", "tool_calling"],
    "task_types": ["implementation", "review"],
    "supports_tools": true
  }
}
```

## Quality tiers

- `1`: light / fast routes.
- `2`: balanced routes (default).
- `3`: strongest routes.

Name-based tier classification is a heuristic. Explicit values in `MODEL_ROUTES_JSON` take precedence. Quota budgets are local run-level guardrails unless a persistent ledger is configured by the runtime.
