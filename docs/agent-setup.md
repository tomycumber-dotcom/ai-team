# LINGUA LEARNING — Coding Agent Environment

## Purpose

This repository's coding automation is separate from the future AI language teacher inside the LINGUA LEARNING product. Coding tasks are started manually from GitHub Actions on `main`.

Gemini Helium is intended to be the lead engineer and central orchestrator: it plans the engineering lifecycle, delegates work to specialist models, assigns task-scoped capabilities, supervises results, coordinates review and validation, and reports every action. Specialist models never receive the supervisor's root GitHub credentials.

## Current control-plane architecture

- `supervisor_orchestrator.py`: central Gemini Helium entry point.
- `permissions.py`: signed, expiring task grants, capability checks, revocation, and audit events.
- `github_app.py`: GitHub App JWT and installation-token minting/revocation.
- `control_plane.py`: supervisor root session and task-scoped delegation broker.
- `run_agent.py`: specialist execution and review pipeline.

The permission broker is a capability boundary inside the trusted runner. It is not a GitHub account permission change for each model identity. Model providers do not receive GitHub tokens; only the trusted broker holds them and authorizes individual operations. Per-task GitHub installation tokens are minted with a permission subset and revoked when the delegation ends.

## GitHub App setup — required for full repository control

The default `GITHUB_TOKEN` in GitHub Actions cannot grant repository-administration permissions or mint narrower installation tokens for delegated agents. Full supervisor authority therefore requires a GitHub App installed on this repository.

Create a GitHub App owned by the repository owner and install it on `tomycumber-dotcom/Lingua-learning`. Grant these **repository permissions**:

| Permission | Access |
|---|---|
| Administration | Read and write |
| Actions | Read and write |
| Checks | Read and write |
| Contents | Read and write |
| Deployments | Read and write |
| Discussions | Read and write |
| Issues | Read and write |
| Metadata | Read-only |
| Pages | Read and write |
| Pull requests | Read and write |
| Repository projects | Read and write |
| Commit statuses | Read and write |
| Workflows | Read and write |

The App installation must include this repository. Do not enable organization-wide access unless it is independently required.

Add these repository Actions secrets:

- `GITHUB_APP_ID`: the App ID.
- `GITHUB_APP_PRIVATE_KEY`: the App's private key PEM.
- `GITHUB_APP_INSTALLATION_ID`: the installation ID for this repository owner.
- `PERMISSION_SIGNING_KEY`: a randomly generated secret of at least 32 characters, used only to sign in-process task grants.

Keep all private keys and signing values in GitHub Actions secrets. Never place them in repository files, task descriptions, or logs.

The workflow must verify that the App installation has effective repository-admin access before the supervisor can claim full-control mode. If the App is missing, under-permissioned, or not installed on the repository, initialization must fail closed. The App's configured permissions are the maximum ceiling: Gemini Helium can issue narrower task tokens, but cannot expand beyond the permissions the App owner granted.

## The single coding entry point

Use **Actions → Gemini Helium Central Supervisor → Run workflow** for all coding tasks. Enter one task with expected behavior, acceptance criteria, and constraints.

The **LINGUA Model Provider Connectivity** workflow is diagnostic only. It tests configured model routes and cannot execute coding tasks.

## Model providers

The configured provider routes are in `scripts/agent/config.py`. Provider availability and quotas can change. The central supervisor should choose specialists according to the current task plan and the routes actually configured. Never claim a provider was called unless the execution report records that call.

## Task execution and outcomes

1. Open **Actions → Gemini Helium Central Supervisor**.
2. Select **Run workflow** on `main`.
3. Inspect the workflow summary and download the execution-report artifact.
4. Inspect every proposed change and all CI checks.
5. Merge manually only after review and explicit approval.

The workflow must not write directly to `main`, force-push, or auto-merge. These are release gates, not restrictions on Gemini Helium's ability to read, plan, delegate, or prepare repository changes.

## Permission model

Gemini Helium's supervisor session receives the maximum repository permissions configured on the installed GitHub App, including repository administration. The supervisor remains responsible for choosing the minimum capabilities required by each delegated task.

Delegated grants are:
- bound to one task and one agent identity;
- restricted by role and capability allowlists;
- signed and time-limited;
- checked before each privileged operation;
- revoked when the task ends;
- recorded in the audit trail.

A model must never receive the supervisor's App private key, installation token, signing key, or unrestricted GitHub credential. It receives only the task tools exposed to it; the trusted broker performs the corresponding operation after authorization.

## Security and operational boundaries

Full repository administration does not mean unrestricted access to secrets, private keys, deployment credentials, or arbitrary shell execution. These remain outside the model context and are not readable through repository tools. GitHub's own owner, organization, billing, and App-installation controls remain authoritative and cannot be bypassed by workflow code.

No model-generated shell commands are executed. File changes are validated and isolated on a task branch. The supervisor may prepare branches and pull requests; merge remains a human approval gate.

## Verification status

A code change is not considered complete merely because it has been committed or a workflow has been edited. Full-control readiness requires all of the following:
- the GitHub App is installed with the permission ceiling above;
- supervisor initialization confirms effective repository-admin access;
- task grants are issued, checked, expired, and revoked in tests;
- delegated models receive only their assigned capabilities;
- GitHub operations are routed through the broker;
- end-to-end workflow tests prove that Gemini Helium can read, write on a task branch, review, and open a PR without exposing credentials to specialist models.

## Implementation status — do not treat scaffolding as completion

The GitHub App authentication layer and signed task-grant primitives are being introduced in the control-plane branch. The current supervisor workflow verifies the App's effective repository-admin access and uses an installation token for publishing. This is a prerequisite, not proof that the full architecture is complete.

The following end-to-end pieces remain required before the requested design is considered operational:
- connect Gemini Helium's live tool-calling loop to the full repository operation catalogue;
- route every privileged GitHub operation through the control-plane broker;
- let Gemini Helium produce structured delegated task manifests with model selection, dependencies, and requested capabilities;
- issue one task-specific grant/token to each delegated worker, enforce it at every tool call, and revoke it on completion, cancellation, timeout, or failure;
- make the specialist pipeline execute Gemini's task graph rather than always invoking one fixed coder followed by fixed reviewers;
- test real read, branch-write, PR, workflow, and repository-settings operations against the installed App;
- verify that no App token, private key, or signing key enters any model prompt or specialist process.

Until those items pass, report the system as **partially wired / not end-to-end ready**. Do not claim that Gemini Helium already has unrestricted operational control merely because the App token can be minted.
