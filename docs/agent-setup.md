# AI Team — Agent Setup

## Operating contract

AI Team is a generic, repository-scoped, three-layer engineering orchestrator:

1. **Supervisor** — inspects the target repository, plans work, assigns capabilities, coordinates specialists, reviews results, and reports status.
2. **Support team** — performs bounded research, architecture, and repository-context tasks.
3. **Worker team** — performs implementation, testing, review, and verification tasks under signed grants.

The system is provider-agnostic. Model routes are configured from the seven provider model-list variables: `EXPLABS_MODELS`, `FREEMODELIN_MODELS`, `GEMINI_MODELS`, `GROQ_MODELS`, `NVIDIA_MODELS`, `OPENROUTER_MODELS`, and `XKIRO_MODELS`. Provider credentials remain in GitHub Actions Secrets; model IDs and endpoint configuration belong in Actions Variables. Never put credentials in repository files, prompts, PR descriptions, or logs.

## Runtime components

| Component | Responsibility |
|---|---|
| `supervisor_orchestrator.py` | Planning, routing, delegation, audit, review, and reporting |
| `github_tools.py` | Typed, capability-gated GitHub operations and sensitive-path filtering |
| `control_plane.py` | Supervisor authority, scoped tokens, delegation, and revocation |
| `permissions.py` | Ed25519-signed task grants, expiry, route binding, and capability ceilings |
| `github_app.py` | GitHub App JWT and short-lived installation-token lifecycle |
| `run_agent.py` | Specialist execution and grant verification |
| `team_budget.py` | Provider quota ledger, route health, and model ranking |
| `smoke_test.py` | Configured-route preflight; minimal mode probes at most one candidate |

## GitHub App configuration

Create and install a GitHub App on the target repository. Grant only the repository permissions required by the enabled typed operations. The App installation permission manifest is the upper bound; each supervisor and specialist installation token must be restricted to the numeric ID of the single target repository.

Configure these repository Actions Secrets:

- `SUPERVISOR_APP_ID`
- `SUPERVISOR_APP_PRIVATE_KEY`
- `SUPERVISOR_APP_INSTALLATION_ID`
- `PERMISSION_SIGNING_KEY` — random value of at least 32 characters.
- The provider API keys required by the selected configured routes.

Do not read or print secret values during repository audits. Secret-name metadata is not equivalent to secret-value access.

## Provider configuration

Use the seven provider model-list variables listed above. Configure provider base URLs and model IDs only for providers actually enabled in the deployment. `MODEL_ROUTES_JSON` may be used for advanced per-route metadata such as provider, endpoint, model, secret-name reference, capability tags, task types, context window, and tool support. Never put credential values in this variable.

A route must be explicitly marked tool-capable and must pass the model-class filter. Audio, embedding, reranking, guard, PII, and decider models are not eligible for repository tool workflows. Keep route metadata accurate; a model must not be marked tool-capable unless it supports the required tool-calling interface.

## Delegation and security

- Every specialist receives a short-lived signed grant and only the GitHub token required by that grant.
- Grants bind the worker identity, task, selected route, work type, capabilities, and expiry.
- Server-side work-type ceilings restrict review, security-audit, inspection, research, and testing grants.
- Parallel dispatch accepts only the explicit read-only capability allowlist. Unknown and write capabilities are rejected.
- GitHub installation tokens are repository-scoped and their returned restrictions are verified fail-closed.
- Sensitive paths, credentials, private keys, generated files, and Git metadata are blocked from repository file tools.
- The App private key, supervisor token, and grant-signing private key are never passed to specialists.
- No direct writes to the default branch, force-pushes, or automatic PR merges are permitted.

## Workflow

1. Run the orchestrator from the approved workflow entry point with an explicit target repository and base branch.
2. Review the generated task plan, specialist reports, changed files, and verification results.
3. Inspect the Draft PR and required CI checks.
4. Merge only after explicit human approval and required branch protection checks.

## Offline validation and live verification

Unit tests and validation workflows must use mocks and fixtures; they must not call external model APIs. Minimal preflight is a live provider operation and must be invoked only when explicitly authorized by the repository owner. A successful offline validation does not prove live provider credentials or live orchestration readiness.

Before production use, the owner must verify GitHub App installation permissions, repository-scoped token behavior, provider configuration, branch protection, required checks, and token revocation through a separately approved controlled run.
