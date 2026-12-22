# LINGUA LEARNING — Coding Agent Environment

## Purpose

This repository's coding automation is separate from the future AI language teacher inside
the LINGUA LEARNING product. Coding tasks are started manually from GitHub Actions on
`main`. The central supervisor creates an isolated branch, delegates to specialist models,
runs bounded checks and reviews, and opens a draft pull request only when reviewable changes
exist. It never merges.

## The single coding entry point

Use **Actions → Gemini Helium Central Supervisor → Run workflow** for all coding tasks.
Enter a specific task with expected behavior, acceptance criteria, and constraints.

Gemini Helium is the central task classifier and planner. It produces a structured plan,
then dispatches it to the specialist pipeline. The pipeline uses xKiro Qwen as the code editor,
Gemini and NVIDIA for independent reviews, and configured free OpenRouter fallbacks when needed.
A single bounded repair round is allowed when reviewers request changes.

The **LINGUA Model Provider Connectivity** workflow is diagnostic only. It tests configured
model routes and cannot execute coding tasks.

## Model roles and routes

| Role | Configured route | Responsibility |
|---|---|---|
| Central supervisor | Gemini API model alias `gemini-helium` | Classify the task, define plan and acceptance criteria, dispatch work |
| Optional standalone planner | Gemini `gemini-3.8-flash` | Used only when the agent is run outside the central workflow |
| Coder | xKiro `qwen/qwen3-coder-plus:free` | Primary code editing through restricted function tools |
| Architect reviewer | NVIDIA `nvidia/nemotron-3.5-super-vl-120b-a12b` | Architecture, scope, maintainability |
| Code reviewer | Gemini `gemini-3.8-flash` | Correctness, edge cases, security |
| UI/UX reviewer | NVIDIA Nemotron 3.5 Super VL | UI code, accessibility, responsive behavior |

### Free fallback order

- Architect review: Gemini, then OpenRouter.
- Code review: OpenRouter, then NVIDIA.
- UI/UX review: OpenRouter, then Gemini.
- Standalone planning: OpenRouter, then NVIDIA.
- xKiro remains the sole code-editing model; review providers are not silently promoted
  into code-writing roles.

OpenRouter's `openrouter/free` route is a best-effort free fallback, not a guarantee of
unlimited availability. No paid-model fallback is configured.

## Required GitHub Actions secrets

Configure these repository Actions secrets:

- `GEMINI_API_KEY` — central supervisor and Gemini review.
- `XKIRO_API_KEY` — required coding model.
- `NVIDIA_API_KEY` — architecture and UI/UX review.
- `OPENROUTER_API_KEY` — free-model fallback.

Secret values must remain in GitHub Actions secrets. Never place them in repository files,
task descriptions, or logs. The connectivity workflow does not reveal secret values.

## Provider connectivity check

1. Open **Actions → LINGUA Model Provider Connectivity**.
2. Select **Run workflow** on `main`.
3. Review the individual `PASS`, `UNAVAILABLE`, or `SKIP` results.
4. xKiro must pass its function/tool-call test.
5. At least one planning/review provider (Gemini, NVIDIA, or OpenRouter) must respond.
6. Optional provider failures are acceptable only if the required minimum remains available.

The latest recorded connectivity run before the current supervisor repair reported PASS for
xKiro, Gemini, NVIDIA, and OpenRouter. Provider quotas, model availability, and credentials
can change, so rerun this check before important work.

## Task execution and outcomes

1. Open **Actions → Gemini Helium Central Supervisor**.
2. Select **Run workflow**, keep the branch set to `main`, and enter one task.
3. Inspect the run summary and download its execution-report artifact.
4. If the task produces reviewed source changes, the workflow publishes an isolated branch
   and opens a draft PR. Review all files and CI results before merging manually.
5. If the task is explicitly read-only or produces no changes, the workflow completes with
   a report artifact and does not attempt to push an empty branch or create an empty PR.
6. If a provider, check, or review gate fails, the workflow fails and records the failure report.

## Repository access and safety boundaries

The agent discovers and reads text files across the repository, including `.github/`, `.ai/`,
`scripts/`, and `docs/`. This avoids the earlier failure where discovery searched only
`src/`, `tests/`, and `public/` even though those folders do not exist in the current repository.

In ordinary mode, it can modify project files broadly, but supervisor control-plane paths
(`.github/`, `.ai/`, `scripts/agent/`, `AGENTS.md`, and `docs/agent-setup.md`) remain
write-protected. To modify those paths, a human must explicitly enable **maintenance_mode**
in the manual workflow form and submit a task specifically scoped to supervisor maintenance.

Even in maintenance mode, the agent cannot read or write environment files, secrets,
credentials, private keys, deployment credentials, Git metadata, or generated dependency/build
directories. There is no arbitrary shell-command tool and no delete-file tool. File changes
are committed only on the isolated task branch, checked, independently reviewed, and submitted
as a draft PR. The supervisor never merges; a human must inspect and merge.

Read-only tasks have the write tool removed from the model's available tool list and a second
dispatch-level write guard. Test subprocesses receive no API keys or GitHub credentials.

## Repository protection

The GitHub connector used for this inspection could not read the repository rulesets or
branch-protection endpoint (GitHub returned 403 for those administrative endpoints).
Therefore the current state of the ruleset and required status checks is **not independently
verified here**. Confirm in Settings → Rules → Rulesets that `main` has an active rule
requiring pull requests and the intended successful checks. Do not treat the branch API's
`protected: false` field alone as proof that no ruleset applies.
