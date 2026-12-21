# LINGUA LEARNING — Coding Agent Environment

## Purpose

This repository coding agent is separate from the future AI language teacher inside
the LINGUA LEARNING product. It runs only when manually started from GitHub Actions
on `main`, creates an isolated task branch, edits permitted application files,
runs checks, requests independent reviews, and opens a pull request. It never merges.

## Selected model roles

| Role | Primary route | Responsibility |
|---|---|---|
| Planner | Gemini `gemini-3.8-flash` | Break down the task and define acceptance criteria |
| Coder | xKiro `qwen/qwen3-coder-plus:free` | Primary code editing through restricted function tools |
| Architect reviewer | NVIDIA `nvidia/nemotron-3.5-super-vl-120b-a12b` | Architecture, scope, maintainability |
| Code reviewer | Gemini `gemini-3.8-flash` | Correctness, edge cases, security |
| UI/UX reviewer | NVIDIA Nemotron 3.5 Super VL | UI code, accessibility, responsive behavior |

### Fallback order

- Planner: OpenRouter `openrouter/free`, then NVIDIA Nemotron.
- Architect review: Gemini, then OpenRouter.
- Code review: NVIDIA, then OpenRouter.
- UI/UX review: OpenRouter, then Gemini.
- xKiro remains the sole code-editing model in the initial configuration because
  it already passed the required function/tool-call connectivity test. The other
  providers are not automatically substituted into code editing.

OpenRouter's `openrouter/free` route selects an available free model and can filter
for tool calling or other capabilities. It is a standby route, not a guarantee of
unlimited availability. The agent uses only the explicitly configured free routes;
there is no paid-model fallback.

## GitHub Actions secrets

Configure these repository Actions secrets:

- `XKIRO_API_KEY` — required for the coding model.
- `GEMINI_API_KEY` — primary planning and code-review route.
- `NVIDIA_API_KEY` — primary architecture and UI/UX review route.
- `OPENROUTER_API_KEY` — free-model fallback route.

`APINEX_API_KEY` is no longer read by the workflow or agent. Existing secrets in
GitHub are not deleted automatically; you may remove that obsolete secret yourself
after confirming no other workflow uses it. Secret values must never be placed in
repository files, task descriptions, or logs.

## Connectivity behavior

1. Open **Actions** and select **LINGUA Coding Agent**.
2. Select **Run workflow**, keep the branch set to `main`, and choose `connectivity`.
3. The test checks each configured provider that has a secret.
4. xKiro must pass its function/tool-call test.
5. At least one of Gemini, NVIDIA, or OpenRouter must respond for planning/review.
6. Other provider failures are reported as unavailable/standby and do not block
   the workflow when the minimum working combination is present.

Connectivity mode does not create a task branch or change application files.
Provider quotas and rate limits can change; a free route is not an unlimited route.

## Starting a coding task

1. Open **Actions** → **LINGUA Coding Agent** → **Run workflow**.
2. Keep the branch set to `main` and select `task`.
3. Enter one specific task with expected behavior and constraints.
4. Wait for the workflow to finish.
5. Inspect the pull request, changed files, model reviews, and checks.
6. Do not merge until you have reviewed and approved the proposed changes.

## Safety boundaries

The coding model can list and read approved project text files and write only
inside `src/`, `tests/`, and `public/`, plus the explicitly allowlisted root
application manifest/configuration files in `AGENTS.md`. It has no shell-command tool.
The check runner accepts only predefined npm script names and strips API keys and
GitHub credentials from test subprocesses.

The agent cannot read or modify secret files, deployment settings, database
credentials, workflow files, or its own supervisor scripts. It cannot push to
`main`, force-push, or merge a pull request.
