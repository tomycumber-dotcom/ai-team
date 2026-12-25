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
4. Run offline validation first. Enable live model execution only after reviewing configured providers, quotas, and the target repository.

The default target is the repository containing the workflow. A different target can be supplied explicitly at dispatch time. Task-scoped grants, token revocation, and protected-file checks remain enforced by the runtime.
