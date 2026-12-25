# AI Team

A reusable, multi-provider AI orchestration engine for repository tasks.

## Three-layer architecture

1. **Supervisor** — plans work, assigns bounded tasks, and enforces acceptance gates.
2. **Support team** — reads repository context and compresses findings.
3. **Worker team** — implements, reviews, tests, and documents isolated subtasks.

## Quick setup

1. Add provider API keys as GitHub Actions Secrets and provider HTTPS base URLs and model lists as Actions Variables. See [.ai/MODEL_CAPABILITY_SCHEMA.md](.ai/MODEL_CAPABILITY_SCHEMA.md).
2. Configure the GitHub App credentials and permission-signing key required by the control plane.
3. Review workflow permissions and branch protections before enabling orchestration.
4. Choose a preflight scope when dispatching: `minimal` (default; one ranked specialist route), `full` (all configured routes plus bounded catalogue discovery), or `skip` (no preflight provider requests). The preflight uses a 16-token output cap and stops probing a provider after a daily quota-exhaustion response.
5. Run offline validation first. Enable live model execution only after reviewing configured providers, quotas, and the target repository.

For reuse from another repository, copy the minimal caller workflow in [`docs/caller-example.yml.example`](docs/caller-example.yml.example) to that repository's `.github/workflows/call-ai-team.yml` and configure the required GitHub App/provider credentials. The caller passes its available credentials with `secrets: inherit` in the reusable-workflow job. The default target is the repository containing the workflow. A different target can be supplied explicitly at dispatch time. Task-scoped grants, token revocation, and protected-file checks remain enforced by the runtime.
