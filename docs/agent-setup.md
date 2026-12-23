# LINGUA LEARNING — Gemini Helium Engineering Control Plane

## Intended operating model

Gemini Helium is the lead engineer and central supervisor, not a passive planner or one reviewer among several. It owns task decomposition, repository inspection, model selection, capability assignment, specialist dispatch, monitoring, review, repair decisions, and the final execution report.

Specialist models work only on tasks Gemini Helium assigns. The role label is free-form and describes the specialist's expertise; it does not impose a fixed permission ceiling. A separate work type (implementation, review, testing, inspection, operations, or release) drives workflow gates but never determines permissions. Gemini chooses the exact capabilities for each grant, including an empty capability set when a model only needs supplied context, bounded by the permissions installed by the repository owner on the GitHub App.

This coding control plane is separate from the future AI language teacher inside the LINGUA LEARNING product.

## Runtime components

| Component | Responsibility |
|---|---|
| `supervisor_orchestrator.py` | Gemini Helium tool-calling loop, decomposition, model routing, delegation, audit, report |
| `github_tools.py` | Capability-gated GitHub repository, branch, file, PR, workflow, settings, ruleset, collaborator, issue, and release operations |
| `control_plane.py` | Root supervisor session, task grants, scoped installation tokens, revocation |
| `permissions.py` | Ed25519-signed task grants, expiry, capability validation, revocation, audit |
| `github_app.py` | GitHub App JWT authentication and short-lived installation-token lifecycle |
| `run_agent.py` | Specialist model execution, local file tools, delegated GitHub tools, checks, specialist report |

## Authority and delegation

1. The trusted workflow starts on `main` and creates an isolated local task branch.
2. Gemini Helium initializes a GitHub App installation token and verifies that the token has the required effective repository permission ceiling.
3. The supervisor creates/reuses the corresponding remote task branch, inspects the repository, and runs its tool-calling loop.
4. Gemini Helium chooses a configured specialist route, free-form task role, work type, and exact capability set, then issues a task-specific grant with expiry.
5. The trusted launcher mints a short-lived GitHub installation token scoped to those capabilities.
6. The specialist receives only its signed grant, a public signature-verification key, its scoped token, its selected model route, and the tools allowed by the grant. It never receives the App private key, supervisor token, or grant-signing private key.
7. Every local or GitHub tool operation checks the task grant. The GitHub operation broker also checks the exact capability before sending the request. File writes/deletes and PR creation are bound to the active task branch; the workflow owns draft-PR publication.
8. On success, failure, or timeout, the supervisor revokes the grant and GitHub installation token. The execution report records issuance, checks, completion/failure, and revocation.
9. Gemini Helium reviews specialist results and can delegate additional reviewer, tester, or repair tasks. The workflow reconciles local specialist commits with any GitHub API branch commits, pushes the task branch, and opens a draft PR when there are reviewable changes.

The supervisor may delegate any capability within the GitHub App's installed permission ceiling. Role names are descriptive rather than hard-coded permission ceilings. Gemini should grant the minimum exact set required for each task.

## Current GitHub operation catalogue

The supervisor operation catalogue currently covers:
- repository identity, visibility, settings, and safe repository-wide file discovery/read;
- branch listing, isolated branch creation/deletion (never the default branch), safe file creation/update/deletion on task branches;
- pull-request listing, inspection, draft creation, update, comments, and formal reviews (merge remains unavailable);
- Actions workflow listing, run inspection, rerun/cancel, dispatch, and secret-name metadata (never secret values);
- repository settings and branch-protection/ruleset inspection and updates;
- collaborator listing, permission updates, and removal (the repository owner cannot be removed);
- issue listing, creation, and updates;
- discussion listing, creation, reading, and comments through GraphQL;
- Projects v2 listing and management;
- Actions secret-name metadata (never secret values), workflow and check-run inspection;
- GitHub Pages configuration/disable, deployment environments, deployments, commit statuses, security alert inspection/resolution (secret scanning, code scanning, Dependabot), and release create/update/delete management.

Security and credential boundaries:
- Security alert tools return alert metadata and evidence locations only; they never return secret values.
- The supervisor must inspect evidence before resolving/dismissing a security alert and leave it open when evidence is insufficient.
- Repository/Dependabot/Codespaces secret values, App private keys, webhook secrets, billing, and organization ownership remain outside model access. Actions secret-name metadata may be listed, but values cannot be read or written by model tools.

Specialist tool lists are filtered by the exact capabilities in their task grant. The catalogue is intentionally explicit rather than exposing arbitrary HTTP requests or shell commands. Additional GitHub API areas can be added as typed operations when required.

## GitHub App setup — required from the repository owner

The default GitHub Actions `GITHUB_TOKEN` cannot provide repository-administration authority or mint independently scoped tokens for each specialist. A GitHub App is therefore required.

Create a GitHub App owned by the repository owner and install it on `tomycumber-dotcom/Lingua-learning`. Grant these repository permissions:

| GitHub App permission | Access |
|---|---|
| Administration | Read and write |
| Actions | Read and write |
| Checks | Read and write |
| Contents | Read and write |
| Deployments | Read and write |
| Environments | Read and write |
| Discussions | Read and write |
| Issues | Read and write |
| Metadata | Read-only |
| Pages | Read and write |
| Pull requests | Read and write |
| Repository projects | Read and write |
| Commit statuses | Read and write |
| Secret scanning alerts | Read and write |
| Code scanning alerts (Security events) | Read and write |
| Dependabot alerts (Vulnerability alerts) | Read and write |
| Workflows | Read and write |

Install the App on this repository. Repository selection must include `Lingua-learning`. The App's installation permissions are the hard maximum; Gemini Helium can delegate narrower subsets but cannot expand beyond the owner's configuration.

Add these **repository Actions secrets**. GitHub reserves the `GITHUB_` prefix, so use the supported `SUPERVISOR_` names below:

- `SUPERVISOR_APP_ID` — the GitHub App ID.
- `SUPERVISOR_APP_PRIVATE_KEY` — the App private key PEM.
- `SUPERVISOR_APP_INSTALLATION_ID` — the installation ID for this repository.
- `PERMISSION_SIGNING_KEY` — a random secret of at least 32 characters. This stays in the supervisor process and is never passed to specialist processes.

The existing provider secrets must also be configured for the selected routes:
- `GEMINI_API_KEY` — Gemini Helium supervisor and Gemini specialist routes.
- `XKIRO_API_KEY` — xKiro coding route.
- `NVIDIA_API_KEY` — NVIDIA specialist routes.
- `OPENROUTER_API_KEY` — configured free fallback routes where used.

Never place any secret value in repository files, prompts, issue text, PR bodies, or logs. Repository secrets are not readable through this system. GitHub does not return stored Actions secret values through its API.

## Running a task

1. Open **Actions → Gemini Helium Central Supervisor**.
2. Select **Run workflow** on `main`.
3. Enter the task with the expected behavior, acceptance criteria, and constraints.
4. Inspect the workflow summary and download the execution-report artifact.
5. Inspect the generated draft PR, its changed files, independent reviews, and required checks.
6. Merge manually only after review and explicit approval.

Do not run the coding workflow from an unapproved branch. The workflow does not write directly to `main`, force-push, or auto-merge. Human merge approval remains a release gate.

## Security boundaries

- The supervisor's root token and App private key stay in the trusted supervisor process.
- Specialists receive task-scoped installation tokens, not the supervisor token.
- Specialists receive only the public key needed to verify the signed grant; they cannot mint or expand grants.
- Grants expire and are revoked on task completion, failure, or timeout.
- Every privileged tool operation checks the exact granted capability.
- Secrets, deployment credentials, private keys, billing, organization ownership, App ownership, and account recovery controls are not exposed to model tools.
- No arbitrary model-generated shell command execution is available.
- Destructive repository operations remain explicit typed tools; deleting the repository, transferring ownership, billing changes, and automatic PR merging are not exposed.

## Verification status

The branch has unit and workflow validation, but the live end-to-end control loop is not yet proven until the repository owner completes GitHub App installation and Actions secrets configuration, then runs a controlled test task.

Full readiness requires a successful live run proving:
- Gemini Helium itself uses the repository tool catalogue and completes the orchestration loop;
- it selects different specialist routes based on the task;
- it grants different capability sets to different specialists;
- a specialist cannot call an ungranted tool or access the supervisor token/private signing key;
- scoped GitHub tokens actually work for the granted operations and are revoked afterward;
- task branch writes, review, checks, report, and draft PR all complete successfully;
- the execution report accurately records each delegation and permission lifecycle.

Until that live test passes, the system must be described as **implemented in code and awaiting live credential-backed verification**, not as fully operational.


## Safe check execution

The specialist runner does not invoke `npm run` or execute scripts declared in `package.json`. Its check tool uses only fixed local executables and fixed arguments:

| Check | Executable | Arguments |
|---|---|---|
| build | `node_modules/.bin/vite` | `build` |
| lint | `node_modules/.bin/eslint` | `.` |
| typecheck | `node_modules/.bin/tsc` | `--noEmit` |
| test | `node_modules/.bin/vitest` | `run` |

The check subprocess receives no API keys, GitHub tokens, or secret-named environment variables. Missing local executables are reported as skipped; the runner does not install or execute a command supplied by the model.
