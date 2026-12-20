# LINGUA LEARNING — Coding Agent Environment

## Purpose

This is the repository coding agent. It is separate from the future AI language
teacher inside the LINGUA LEARNING product.

The agent runs only when manually started from GitHub Actions on the main branch.
It creates a task branch, edits allowed application folders, runs available checks,
asks independent models to review the changes, and opens a pull request. It never
merges a pull request.

## Model assignments

| Role | Model | Provider | Responsibility |
|---|---|---|---|
| Planner | GPT-6 Luna — `free/gpt-6-luna` | APInex | Break down the task and define acceptance criteria |
| Coder | Qwen3 Coder Plus — `qwen/qwen3-coder-plus:free` | xKiro | Read and edit application files using restricted tools |
| Architect reviewer | DeepSeek V4 Pro — `free/deepseek-v4-pro-0813` | APInex | Review architecture, scope, and maintainability |
| Code reviewer | Kimi K3.1 Pro — `moonshotai/kimi-k3.1-pro` | NVIDIA | Review correctness, edge cases, and security |
| UI/UX reviewer | Nemotron 3.5 Super VL — `nvidia/nemotron-3.5-super-vl-120b-a12b` | NVIDIA | Review UI code, accessibility, and visual implementation risks |

The UI/UX reviewer receives the code diff in this first version. It does not
claim to have inspected a rendered screenshot unless a later workflow version
explicitly supplies one.

## Required repository secrets

The workflow reads these names only:

- `APINEX_API_KEY`
- `XKIRO_API_KEY`
- `NVIDIA_API_KEY`

The existing `GEMINI_API_KEY` is not used because no selected model is assigned
to the Gemini API. No secret values belong in repository files, issue text, or logs.
The former Experiential Labs key is not used.

## Free-only policy

- Only the exact model IDs listed above are configured.
- There is no paid-model fallback and no automatic provider substitution.
- If a provider rejects a request because its free quota or trial allowance is
  exhausted, the run stops and reports the failure.
- APInex and xKiro free allowances are finite and may be weighted or daily.
  NVIDIA API trial availability is subject to NVIDIA's current account and
  service limits. A zero-priced route is not an unlimited route.

## First-time connection test

1. Open the repository on GitHub and select **Actions**.
2. Select **LINGUA Coding Agent**, then **Run workflow**.
3. Keep the branch set to `main`.
4. Select mode `connectivity` and start the workflow.
5. Confirm that all five model routes report PASS. Qwen must also pass a tool-call test.
6. If a route fails, do not start coding tasks until its provider access is corrected.

The connectivity mode makes small requests and does not create a branch or change repository files.

## How to start a coding task

1. Open **Actions** and select **LINGUA Coding Agent**.
2. Select **Run workflow** and keep the branch set to `main`.
3. Select mode `task`.
4. Enter one specific task, including expected behavior and constraints.
5. Start the workflow and wait for it to finish.
6. Open the pull request link in the workflow summary.
7. Review the changed files, model reviews, and checks. Do not merge until you approve.

## Safety boundaries

The coding model can list and read approved project text files and write only
inside `src/`, `tests/`, and `public/`, plus the six explicitly allowlisted
root application manifest/configuration files in `AGENTS.md`. It has no shell-command tool.
The check runner accepts only predefined npm script names and strips API keys
and GitHub credentials from the test subprocess environment.

The agent cannot read or modify secret files, deployment settings, database
credentials, workflow files, or its own supervisor scripts. It cannot push to
`main`, force-push, or merge a pull request.

The GitHub workflow itself has write permission only because it must create a
task branch and pull request. That permission is not passed to the model process.
