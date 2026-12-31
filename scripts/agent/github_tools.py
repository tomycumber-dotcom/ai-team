"""Capability-gated GitHub repository operations for Gemini Helium.

All operations use short-lived GitHub App installation tokens owned by the
trusted control plane. Tokens are never returned in tool results or model context.
"""
from __future__ import annotations

import base64
import json
import re
from typing import Any
import urllib.error
import urllib.request
from urllib.parse import quote

from control_plane import SupervisorControlPlane
from permissions import SUPERVISOR_CAPABILITIES


def _is_rulesets_plan_restriction(error: Exception) -> bool:
    """Recognize only GitHub's explicit plan-gated repository-rulesets response."""
    message = str(error).lower()
    return (
        "403" in message
        and "upgrade to github pro" in message
        and "ruleset" in message
    )


SENSITIVE_PARTS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build",
    "coverage", ".next", ".cache", ".github/workflows", ".ai-team-engine",
}
SENSITIVE_NAMES = {
    ".dev.vars", ".netrc", ".npmrc", ".pypirc", "credentials.json",
    "secrets.json", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
    "authorized_keys", "known_hosts",
}
SENSITIVE_SUFFIXES = (
    ".pem", ".key", ".p12", ".pfx", ".keystore", ".tfstate",
    ".tfvars", ".asc", ".gpg", ".p8",
)
MAX_READ_BYTES = 120_000
MAX_WRITE_BYTES = 120_000


def safe_repo_path(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("A non-empty repository-relative path is required.")
    if (
        value != value.strip()
        or "\n" in value or "\r" in value
        or "\\n" in value or "\\r" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or value.startswith(("'", '"')) or value.endswith(("'", '"'))
        or re.search(r"<value#[^>]*>", value, re.IGNORECASE)
    ):
        raise ValueError("Invalid repository path: remove quotes, control characters, newlines, or <value#...> placeholders and retry with a clean relative path.")
    raw = value.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:/", raw):
        raise ValueError("Absolute paths are not allowed.")
    path = raw
    if not path or any(part in {"", ".", ".."} for part in path.split("/")):
        raise ValueError("A normalized repository-relative path is required.")
    parts = path.split("/")
    name = parts[-1].lower()
    lowered = tuple(part.lower() for part in parts)
    if any(part in SENSITIVE_PARTS for part in lowered) or path.casefold().startswith((".github/workflows/", ".ai-team-engine/")):
        raise PermissionError("Generated, workflow, engine, and private repository paths are not accessible.")
    if any("secret" in part or "credential" in part for part in lowered):
        raise PermissionError("Secret and credential-like repository paths are not accessible.")
    if name in SENSITIVE_NAMES or name.startswith(".env") or name.endswith(SENSITIVE_SUFFIXES):
        raise PermissionError("Credential and secret files are not accessible.")
    return path


TOOL_CAPABILITIES = {
    "repository_overview": "repo.discover",
    "list_repository_files": "repo.discover",
    "list_branches": "repo.discover",
    "read_repository_file": "repo.read",
    "create_task_branch": "branch.create",
    "write_repository_file": "repo.write",
    "delete_repository_file": "repo.delete_file",
    "delete_task_branch": "branch.delete",
    "list_pull_requests": "pull_request.read",
    "read_pull_request": "pull_request.read",
    "create_pull_request": "pull_request.create",
    "update_pull_request": "pull_request.create",
    "submit_pull_request_review": "pull_request.review",
    "create_pull_request_comment": "pull_request.review",
    "list_workflows": "workflow.read",
    "list_workflow_runs": "workflow.read",
    "list_action_secrets": "actions.secrets.read",
    "list_check_runs": "checks.read",
    "read_workflow_run": "workflow.read",
    "dispatch_workflow": "workflow.dispatch",
    "rerun_workflow": "workflow.dispatch",
    "cancel_workflow_run": "workflow.dispatch",
    "read_repository_settings": "repository.settings.read",
    "update_repository_settings": "repository.settings.write",
    "read_branch_protection": "repository.settings.read",
    "update_branch_protection": "repository.settings.write",
    "list_repository_rulesets": "repository.settings.read",
    "read_repository_ruleset": "repository.settings.read",
    "create_repository_ruleset": "repository.settings.write",
    "update_repository_ruleset": "repository.settings.write",
    "delete_repository_ruleset": "repository.settings.write",
    "read_pages_configuration": "pages.read",
    "update_pages_configuration": "pages.write",
    "disable_pages": "pages.write",
    "list_deployments": "deployments.read",
    "create_deployment": "deployments.write",
    "create_deployment_status": "deployments.write",
    "list_environments": "environments.read",
    "update_environment": "environments.write",
    "delete_environment": "environments.write",
    "list_secret_scanning_alerts": "secret_scanning.read",
    "update_secret_scanning_alert": "secret_scanning.write",
    "list_code_scanning_alerts": "code_scanning.read",
    "update_code_scanning_alert": "code_scanning.write",
    "list_dependabot_alerts": "dependabot.read",
    "update_dependabot_alert": "dependabot.write",
    "list_commit_statuses": "statuses.read",
    "create_commit_status": "statuses.write",
    "list_collaborators": "collaborators.read",
    "update_collaborator_permission": "collaborators.manage",
    "remove_collaborator": "collaborators.manage",
    "list_issues": "issues.read",
    "create_issue": "issues.write",
    "update_issue": "issues.write",
    "list_repository_discussions": "discussions.read",
    "list_discussion_categories": "discussions.read",
    "read_discussion": "discussions.read",
    "create_discussion": "discussions.write",
    "comment_on_discussion": "discussions.write",
    "list_repository_projects": "projects.read",
    "create_repository_project": "projects.write",
    "update_repository_project": "projects.write",
    "delete_repository_project": "projects.write",
    "add_item_to_repository_project": "projects.write",
    "list_releases": "releases.read",
    "read_release": "releases.read",
    "create_release": "releases.write",
    "delete_release": "releases.write",
    "update_release": "releases.write",
}

TOOL_REQUIRED_CAPABILITIES = {
    "list_repository_files": frozenset({"repo.discover", "repo.read"}),
    "create_task_branch": frozenset({"branch.create", "repo.read"}),
    "write_repository_file": frozenset({"repo.write", "repo.read"}),
    "delete_repository_file": frozenset({"repo.delete_file", "repo.read"}),
    "delete_task_branch": frozenset({"branch.delete", "repo.read"}),
    "create_discussion": frozenset({"discussions.write", "discussions.read"}),
    "create_repository_project": frozenset({"projects.write", "projects.read"}),
}


TOOL_DECLARATIONS = [
    {"name": "repository_overview", "description": "Read repository identity, default branch, permissions, and visibility.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "list_repository_files", "description": "List safe repository files at a branch or commit. Requires repo.discover and repo.read. Secrets and generated paths are omitted.", "parameters": {"type": "OBJECT", "properties": {"ref": {"type": "STRING"}}, "required": ["ref"]}},
    {"name": "list_branches", "description": "List repository branches and their current commit SHAs.", "parameters": {"type": "OBJECT", "properties": {"per_page": {"type": "INTEGER"}}, "required": []}},
    {"name": "read_repository_file", "description": "Read one safe text file from a branch or commit.", "parameters": {"type": "OBJECT", "properties": {"path": {"type": "STRING"}, "ref": {"type": "STRING"}}, "required": ["path", "ref"]}},
    {"name": "create_task_branch", "description": "Create a new task branch from a base ref. Requires branch.create and repo.read. Never use main as a write target.", "parameters": {"type": "OBJECT", "properties": {"branch": {"type": "STRING"}, "base": {"type": "STRING"}}, "required": ["branch", "base"]}},
    {"name": "write_repository_file", "description": "Create or update a safe text file on a non-default task branch. Requires repo.write and repo.read; protected supervisor files additionally require supervisor.config.write.", "parameters": {"type": "OBJECT", "properties": {"path": {"type": "STRING"}, "branch": {"type": "STRING"}, "content": {"type": "STRING"}, "message": {"type": "STRING"}}, "required": ["path", "branch", "content", "message"]}},
    {"name": "delete_repository_file", "description": "Delete a file from a non-default task branch. Requires repo.delete_file and repo.read; protected supervisor files additionally require supervisor.config.write.", "parameters": {"type": "OBJECT", "properties": {"path": {"type": "STRING"}, "branch": {"type": "STRING"}, "message": {"type": "STRING"}}, "required": ["path", "branch", "message"]}},
    {"name": "delete_task_branch", "description": "Delete a non-default task branch. Never delete main or the repository default branch.", "parameters": {"type": "OBJECT", "properties": {"branch": {"type": "STRING"}}, "required": ["branch"]}},
    {"name": "list_pull_requests", "description": "List pull requests with state, head, base, and checks metadata.", "parameters": {"type": "OBJECT", "properties": {"state": {"type": "STRING"}}, "required": ["state"]}},
    {"name": "read_pull_request", "description": "Read one pull request and its changed files.", "parameters": {"type": "OBJECT", "properties": {"number": {"type": "INTEGER"}}, "required": ["number"]}},
    {"name": "submit_pull_request_review", "description": "Submit an approve, request-changes, or comment review on a pull request.", "parameters": {"type": "OBJECT", "properties": {"number": {"type": "INTEGER"}, "event": {"type": "STRING", "enum": ["APPROVE", "REQUEST_CHANGES", "COMMENT"]}, "body": {"type": "STRING"}}, "required": ["number", "event", "body"]}},
    {"name": "create_pull_request_comment", "description": "Add a comment to a pull request conversation.", "parameters": {"type": "OBJECT", "properties": {"number": {"type": "INTEGER"}, "body": {"type": "STRING"}}, "required": ["number", "body"]}},
    {"name": "update_pull_request", "description": "Update a pull request title, body, base branch, or open/closed state. Does not merge it.", "parameters": {"type": "OBJECT", "properties": {"number": {"type": "INTEGER"}, "fields": {"type": "OBJECT"}}, "required": ["number", "fields"]}},
    {"name": "create_pull_request", "description": "Create a pull request from a task branch. It is always created as a draft.", "parameters": {"type": "OBJECT", "properties": {"head": {"type": "STRING"}, "base": {"type": "STRING"}, "title": {"type": "STRING"}, "body": {"type": "STRING"}}, "required": ["head", "base", "title", "body"]}},
    {"name": "list_workflows", "description": "List repository GitHub Actions workflows.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "list_action_secrets", "description": "List repository Actions secret names and timestamps only; secret values are never returned.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "list_check_runs", "description": "List check runs for a commit, branch, or ref.", "parameters": {"type": "OBJECT", "properties": {"ref": {"type": "STRING"}}, "required": ["ref"]}},
    {"name": "list_workflow_runs", "description": "List recent GitHub Actions workflow runs.", "parameters": {"type": "OBJECT", "properties": {"branch": {"type": "STRING"}, "per_page": {"type": "INTEGER"}}, "required": ["branch"]}},
    {"name": "read_workflow_run", "description": "Read one workflow run and its job/check outcomes.", "parameters": {"type": "OBJECT", "properties": {"run_id": {"type": "INTEGER"}}, "required": ["run_id"]}},
    {"name": "rerun_workflow", "description": "Re-run a completed GitHub Actions workflow run.", "parameters": {"type": "OBJECT", "properties": {"run_id": {"type": "INTEGER"}}, "required": ["run_id"]}},
    {"name": "cancel_workflow_run", "description": "Cancel an in-progress GitHub Actions workflow run.", "parameters": {"type": "OBJECT", "properties": {"run_id": {"type": "INTEGER"}}, "required": ["run_id"]}},
    {"name": "dispatch_workflow", "description": "Dispatch an existing workflow on an explicitly named branch.", "parameters": {"type": "OBJECT", "properties": {"workflow_id": {"type": "STRING"}, "ref": {"type": "STRING"}, "inputs": {"type": "OBJECT"}}, "required": ["workflow_id", "ref"]}},
    {"name": "read_repository_settings", "description": "Read repository settings and effective App permissions.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "update_repository_settings", "description": "Update only explicitly allowed repository settings fields.", "parameters": {"type": "OBJECT", "properties": {"settings": {"type": "OBJECT"}}, "required": ["settings"]}},
    {"name": "read_branch_protection", "description": "Read branch protection settings for a named branch.", "parameters": {"type": "OBJECT", "properties": {"branch": {"type": "STRING"}}, "required": ["branch"]}},
    {"name": "update_branch_protection", "description": "Update protection on a branch. Requires explicit maintenance authorization and owner-configured App permissions.", "parameters": {"type": "OBJECT", "properties": {"branch": {"type": "STRING"}, "protection": {"type": "OBJECT"}}, "required": ["branch", "protection"]}},
    {"name": "list_repository_rulesets", "description": "List repository rulesets and enforcement status. GitHub may deny this endpoint on private repositories under some plans; in that specific case report NOT VERIFIED and continue other checks rather than failing the supervisor.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "read_repository_ruleset", "description": "Read one repository ruleset by ID. If GitHub explicitly denies access because of a plan restriction, report NOT VERIFIED and continue; do not infer that the ruleset is absent.", "parameters": {"type": "OBJECT", "properties": {"ruleset_id": {"type": "INTEGER"}}, "required": ["ruleset_id"]}},
    {"name": "create_repository_ruleset", "description": "Create a repository ruleset using GitHub's ruleset schema.", "parameters": {"type": "OBJECT", "properties": {"ruleset": {"type": "OBJECT"}}, "required": ["ruleset"]}},
    {"name": "update_repository_ruleset", "description": "Update an existing repository ruleset.", "parameters": {"type": "OBJECT", "properties": {"ruleset_id": {"type": "INTEGER"}, "ruleset": {"type": "OBJECT"}}, "required": ["ruleset_id", "ruleset"]}},
    {"name": "delete_repository_ruleset", "description": "Delete a repository ruleset by ID.", "parameters": {"type": "OBJECT", "properties": {"ruleset_id": {"type": "INTEGER"}}, "required": ["ruleset_id"]}},
    {"name": "read_pages_configuration", "description": "Read GitHub Pages configuration.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "disable_pages", "description": "Disable GitHub Pages for this repository.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "update_pages_configuration", "description": "Update GitHub Pages build configuration.", "parameters": {"type": "OBJECT", "properties": {"configuration": {"type": "OBJECT"}}, "required": ["configuration"]}},
    {"name": "list_deployments", "description": "List repository deployments.", "parameters": {"type": "OBJECT", "properties": {"environment": {"type": "STRING"}}, "required": []}},
    {"name": "create_deployment", "description": "Create a deployment for an explicit ref and environment.", "parameters": {"type": "OBJECT", "properties": {"ref": {"type": "STRING"}, "environment": {"type": "STRING"}, "description": {"type": "STRING"}, "required_contexts": {"type": "ARRAY", "items": {"type": "STRING"}}}, "required": ["ref", "environment"]}},
    {"name": "list_environments", "description": "List deployment environments and protection settings.", "parameters": {"type": "OBJECT", "properties": {"per_page": {"type": "INTEGER"}}, "required": []}},
    {"name": "update_environment", "description": "Create or update a deployment environment and its protection rules.", "parameters": {"type": "OBJECT", "properties": {"environment": {"type": "STRING"}, "configuration": {"type": "OBJECT"}}, "required": ["environment", "configuration"]}},
    {"name": "delete_environment", "description": "Delete a deployment environment.", "parameters": {"type": "OBJECT", "properties": {"environment": {"type": "STRING"}}, "required": ["environment"]}},
    {"name": "list_secret_scanning_alerts", "description": "List secret-scanning alert metadata and locations; secret values are never returned.", "parameters": {"type": "OBJECT", "properties": {"state": {"type": "STRING", "enum": ["open", "resolved"]}, "per_page": {"type": "INTEGER"}}, "required": []}},
    {"name": "update_secret_scanning_alert", "description": "Resolve or reopen a secret-scanning alert without exposing its secret value.", "parameters": {"type": "OBJECT", "properties": {"number": {"type": "INTEGER"}, "state": {"type": "STRING", "enum": ["open", "resolved"]}, "resolution": {"type": "STRING", "enum": ["false_positive", "wont_fix", "revoked", "used_in_tests", "pattern_edited"]}}, "required": ["number", "state"]}},
    {"name": "list_code_scanning_alerts", "description": "List code-scanning alert metadata and locations.", "parameters": {"type": "OBJECT", "properties": {"state": {"type": "STRING", "enum": ["open", "dismissed", "fixed"]}, "per_page": {"type": "INTEGER"}}, "required": []}},
    {"name": "update_code_scanning_alert", "description": "Dismiss or reopen a code-scanning alert with a reason.", "parameters": {"type": "OBJECT", "properties": {"number": {"type": "INTEGER"}, "state": {"type": "STRING", "enum": ["open", "dismissed"]}, "dismissed_reason": {"type": "STRING", "enum": ["false positive", "won't fix", "used in tests", "not applicable"]}, "dismissed_comment": {"type": "STRING"}}, "required": ["number", "state"]}},
    {"name": "list_dependabot_alerts", "description": "List Dependabot vulnerability alert metadata.", "parameters": {"type": "OBJECT", "properties": {"state": {"type": "STRING", "enum": ["open", "dismissed", "fixed"]}, "per_page": {"type": "INTEGER"}}, "required": []}},
    {"name": "update_dependabot_alert", "description": "Dismiss or reopen a Dependabot alert with a reason.", "parameters": {"type": "OBJECT", "properties": {"number": {"type": "INTEGER"}, "state": {"type": "STRING", "enum": ["open", "dismissed"]}, "dismissed_reason": {"type": "STRING", "enum": ["fix_started", "inaccurate", "no_bandwidth", "not_used", "tolerable_risk"]}, "dismissed_comment": {"type": "STRING"}}, "required": ["number", "state"]}},
    {"name": "create_deployment_status", "description": "Set a status on an existing deployment.", "parameters": {"type": "OBJECT", "properties": {"deployment_id": {"type": "INTEGER"}, "state": {"type": "STRING", "enum": ["error", "failure", "inactive", "in_progress", "queued", "pending", "success"]}, "description": {"type": "STRING"}, "environment_url": {"type": "STRING"}}, "required": ["deployment_id", "state"]}},
    {"name": "list_commit_statuses", "description": "List commit status contexts for a ref.", "parameters": {"type": "OBJECT", "properties": {"ref": {"type": "STRING"}}, "required": ["ref"]}},
    {"name": "create_commit_status", "description": "Create a commit status context for a commit SHA.", "parameters": {"type": "OBJECT", "properties": {"sha": {"type": "STRING"}, "state": {"type": "STRING", "enum": ["error", "failure", "pending", "success"]}, "context": {"type": "STRING"}, "description": {"type": "STRING"}, "target_url": {"type": "STRING"}}, "required": ["sha", "state", "context"]}},
    {"name": "list_collaborators", "description": "List repository collaborators and their permission levels.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "remove_collaborator", "description": "Remove a collaborator from the repository. The repository owner cannot be removed.", "parameters": {"type": "OBJECT", "properties": {"username": {"type": "STRING"}}, "required": ["username"]}},
    {"name": "update_collaborator_permission", "description": "Grant or change a collaborator's repository role. Never remove the repository owner.", "parameters": {"type": "OBJECT", "properties": {"username": {"type": "STRING"}, "permission": {"type": "STRING"}}, "required": ["username", "permission"]}},
    {"name": "list_issues", "description": "List repository issues (excluding pull requests).", "parameters": {"type": "OBJECT", "properties": {"state": {"type": "STRING"}}, "required": ["state"]}},
    {"name": "update_issue", "description": "Update an issue title, body, state, labels, or assignees.", "parameters": {"type": "OBJECT", "properties": {"number": {"type": "INTEGER"}, "fields": {"type": "OBJECT"}}, "required": ["number", "fields"]}},
    {"name": "list_releases", "description": "List repository releases.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "read_release", "description": "Read one release by ID.", "parameters": {"type": "OBJECT", "properties": {"release_id": {"type": "INTEGER"}}, "required": ["release_id"]}},
    {"name": "update_release", "description": "Update release name, body, draft, prerelease, or latest status.", "parameters": {"type": "OBJECT", "properties": {"release_id": {"type": "INTEGER"}, "fields": {"type": "OBJECT"}}, "required": ["release_id", "fields"]}},
    {"name": "delete_release", "description": "Delete one release by ID. Does not delete its tag.", "parameters": {"type": "OBJECT", "properties": {"release_id": {"type": "INTEGER"}}, "required": ["release_id"]}},
    {"name": "list_repository_discussions", "description": "List repository discussions using the GitHub GraphQL API.", "parameters": {"type": "OBJECT", "properties": {"first": {"type": "INTEGER"}}, "required": []}},
    {"name": "list_discussion_categories", "description": "List discussion categories and their node IDs.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "read_discussion", "description": "Read one discussion by its number.", "parameters": {"type": "OBJECT", "properties": {"number": {"type": "INTEGER"}}, "required": ["number"]}},
    {"name": "list_repository_projects", "description": "List repository Projects v2 boards.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "create_repository_project", "description": "Create a repository Projects v2 board. Requires projects.write and projects.read.", "parameters": {"type": "OBJECT", "properties": {"title": {"type": "STRING"}}, "required": ["title"]}},
    {"name": "update_repository_project", "description": "Update a Projects v2 board title, description, or closed state.", "parameters": {"type": "OBJECT", "properties": {"project_id": {"type": "STRING"}, "title": {"type": "STRING"}, "short_description": {"type": "STRING"}, "closed": {"type": "BOOLEAN"}}, "required": ["project_id"]}},
    {"name": "delete_repository_project", "description": "Delete a repository Projects v2 board.", "parameters": {"type": "OBJECT", "properties": {"project_id": {"type": "STRING"}}, "required": ["project_id"]}},
    {"name": "add_item_to_repository_project", "description": "Add an issue or pull request node to a Projects v2 board.", "parameters": {"type": "OBJECT", "properties": {"project_id": {"type": "STRING"}, "content_id": {"type": "STRING"}}, "required": ["project_id", "content_id"]}},
    {"name": "create_discussion", "description": "Create a repository discussion in an existing category. Requires discussions.write and discussions.read.", "parameters": {"type": "OBJECT", "properties": {"category_id": {"type": "STRING"}, "title": {"type": "STRING"}, "body": {"type": "STRING"}}, "required": ["category_id", "title", "body"]}},
    {"name": "comment_on_discussion", "description": "Add a comment to a discussion by its node ID.", "parameters": {"type": "OBJECT", "properties": {"discussion_id": {"type": "STRING"}, "body": {"type": "STRING"}}, "required": ["discussion_id", "body"]}},
    {"name": "create_issue", "description": "Create a repository issue.", "parameters": {"type": "OBJECT", "properties": {"title": {"type": "STRING"}, "body": {"type": "STRING"}}, "required": ["title", "body"]}},
    {"name": "create_release", "description": "Create a GitHub release from an existing tag.", "parameters": {"type": "OBJECT", "properties": {"tag_name": {"type": "STRING"}, "name": {"type": "STRING"}, "body": {"type": "STRING"}, "draft": {"type": "BOOLEAN"}, "prerelease": {"type": "BOOLEAN"}}, "required": ["tag_name", "name", "body"]}},
]


def openai_tool_declarations(capabilities: set[str] | frozenset[str]) -> list[dict[str, Any]]:
    """Expose only GitHub tools whose exact capability is present in a delegated grant."""
    def normalize_schema(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: (item.lower() if key == "type" and isinstance(item, str) else normalize_schema(item))
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [normalize_schema(item) for item in value]
        return value

    result = []
    for declaration in TOOL_DECLARATIONS:
        capability = TOOL_CAPABILITIES[declaration["name"]]
        required = TOOL_REQUIRED_CAPABILITIES.get(declaration["name"], frozenset({capability}))
        if not required.issubset(capabilities):
            continue
        result.append({
            "type": "function",
            "function": {
                "name": declaration["name"],
                "description": declaration["description"],
                "parameters": normalize_schema(declaration["parameters"]),
            },
        })
    return result


class GitHubOperationBroker:
    def __init__(
        self,
        control_plane: SupervisorControlPlane | None = None,
        *,
        repository: str | None = None,
        token: str | None = None,
        granted_capabilities: set[str] | frozenset[str] | None = None,
        allowed_branch: str | None = None,
    ) -> None:
        self.control_plane = control_plane
        self.repository = repository or (control_plane.repository if control_plane else "")
        if not self.repository or "/" not in self.repository:
            raise ValueError("A repository in owner/name form is required.")
        self.owner, self.name = self.repository.split("/", 1)
        self.token = token
        self.granted_capabilities = frozenset(granted_capabilities or ())
        self.allowed_branch = allowed_branch
        if control_plane is None and (not token or not allowed_branch):
            raise ValueError("A delegated GitHub token and task branch are required.")

    def _call(self, capability: str, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if capability not in SUPERVISOR_CAPABILITIES:
            raise PermissionError("Unknown supervisor capability.")
        if self.control_plane is not None:
            token = self.control_plane.supervisor_token
            if not token:
                raise PermissionError("Supervisor root session is not initialized.")
            return self.control_plane.github.request_with_token(token, method, path, payload)
        if capability not in self.granted_capabilities:
            raise PermissionError(f"Delegated task grant does not authorize {capability}.")
        request = urllib.request.Request(
            "https://api.github.com" + path,
            data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            method=method.upper(),
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "LINGUA-LEARNING-delegated-agent",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:800]
            raise RuntimeError(f"GitHub API returned HTTP {exc.code}: {detail}") from exc

    def _graphql(self, capability: str, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        if self.control_plane is not None:
            token = self.control_plane.supervisor_token
            if not token:
                raise PermissionError("Supervisor root session is not initialized.")
        else:
            if capability not in self.granted_capabilities:
                raise PermissionError(f"Delegated task grant does not authorize {capability}.")
            token = self.token
        request = urllib.request.Request(
            "https://api.github.com/graphql",
            data=json.dumps({"query": query, "variables": variables}).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "User-Agent": "LINGUA-LEARNING-Gemini-Helium",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:800]
            raise RuntimeError(f"GitHub GraphQL API returned HTTP {exc.code}: {detail}") from exc
        errors = payload.get("errors") or []
        if errors:
            raise RuntimeError("GitHub GraphQL operation failed: " + json.dumps(errors[:3])[:1500])
        return payload.get("data") or {}


    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        capability = TOOL_CAPABILITIES.get(name)
        if capability is None:
            raise PermissionError("Unknown GitHub operation.")
        required = TOOL_REQUIRED_CAPABILITIES.get(name, frozenset({capability}))
        if self.control_plane is None and not required.issubset(self.granted_capabilities):
            missing = sorted(required - self.granted_capabilities)
            raise PermissionError("Delegated task grant is missing required capabilities: " + ", ".join(missing))
        if name == "repository_overview":
            result = self._call(capability, "GET", f"/repos/{self.repository}")
            return {key: result.get(key) for key in ("full_name", "private", "visibility", "default_branch", "archived", "disabled", "permissions")}
        if name == "list_branches":
            per_page = max(1, min(int(arguments.get("per_page", 100)), 100))
            result = self._call(capability, "GET", f"/repos/{self.repository}/branches?per_page={per_page}")
            return {"branches": [{k: b.get(k) for k in ("name", "protected", "commit")} for b in result]}
        if name == "list_repository_files":
            ref = str(arguments["ref"]).strip()
            if not ref or len(ref) > 200:
                raise ValueError("A valid ref is required.")
            if re.fullmatch(r"[0-9a-fA-F]{7,40}", ref):
                commit_sha = ref
            else:
                reference = self._call("repo.read", "GET", f"/repos/{self.repository}/git/ref/heads/{quote(ref, safe='/')}")
                commit_sha = reference.get("object", {}).get("sha")
                if not commit_sha:
                    raise RuntimeError("GitHub did not resolve the requested branch to a commit.")
            commit = self._call("repo.read", "GET", f"/repos/{self.repository}/git/commits/{commit_sha}")
            tree_sha = commit.get("tree", {}).get("sha")
            if not tree_sha:
                raise RuntimeError("GitHub did not return the commit tree SHA.")
            result = self._call(capability, "GET", f"/repos/{self.repository}/git/trees/{tree_sha}?recursive=1")
            files = [
                item["path"] for item in result.get("tree", [])
                if item.get("type") == "blob"
                and self._safe_listing_path(item["path"])
            ]
            return {"files": files[:5000], "count": len(files), "truncated": len(files) > 5000, "tree_truncated": result.get("truncated", False)}
        if name == "read_repository_file":
            path = safe_repo_path(str(arguments["path"]))
            ref = str(arguments["ref"]).strip()
            result = self._call(capability, "GET", f"/repos/{self.repository}/contents/{quote(path, safe='/')}?ref={quote(ref, safe='')}")
            if result.get("encoding") != "base64":
                raise ValueError("The requested file is not available as base64 text content.")
            raw = base64.b64decode(result.get("content", "")).decode("utf-8")
            if len(raw.encode("utf-8")) > MAX_READ_BYTES:
                raise ValueError("File exceeds the supervisor read limit.")
            return {"path": path, "ref": ref, "sha": result.get("sha"), "content": raw}
        if name == "create_task_branch":
            branch = str(arguments["branch"]).strip()
            base = str(arguments["base"]).strip()
            if branch == "main" or branch.startswith("main/") or not re.fullmatch(r"[A-Za-z0-9._/-]{1,180}", branch):
                raise PermissionError("A unique non-main task branch name is required.")
            if self.allowed_branch and branch != self.allowed_branch:
                raise PermissionError("This workflow may create or use only its assigned task branch.")
            if base == "main" and branch == "main":
                raise PermissionError("Direct main writes are forbidden.")
            if not re.fullmatch(r"[A-Za-z0-9._/-]{1,180}", base):
                raise ValueError("A valid base branch name is required.")
            base_ref = self._call("repo.read", "GET", f"/repos/{self.repository}/git/ref/heads/{quote(base, safe='/')}")
            sha = base_ref["object"]["sha"]
            created = self._call(capability, "POST", f"/repos/{self.repository}/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})
            return {"branch": branch, "sha": created.get("object", {}).get("sha")}
        if name == "write_repository_file":
            path = safe_repo_path(str(arguments["path"]))
            protected = (
                path in {"AGENTS.md", "docs/agent-setup.md"}
                or any(path == prefix or path.startswith(prefix + "/") for prefix in (".github", ".ai", "scripts/agent"))
            )
            if protected and self.control_plane is None and "supervisor.config.write" not in self.granted_capabilities:
                raise PermissionError("Protected supervisor files require the separately delegated supervisor.config.write capability.")
            branch = str(arguments["branch"]).strip()
            if not re.fullmatch(r"[A-Za-z0-9._/-]{1,180}", branch):
                raise ValueError("A valid task branch name is required.")
            if branch in {"main", "master"}:
                raise PermissionError("Direct writes to the default branch are forbidden.")
            if self.allowed_branch and branch != self.allowed_branch:
                raise PermissionError("Specialists may write files only on the supervisor-assigned task branch.")
            content = str(arguments["content"])
            if path.casefold().endswith(".json"):
                try:
                    json.loads(content)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"Invalid JSON for {path}: {exc.msg} at line {exc.lineno}, column {exc.colno}. "
                        "Remove leading <value#...> artifacts or other non-JSON text and retry."
                    ) from exc
            repo_info = self._call("repo.read", "GET", f"/repos/{self.repository}")
            if branch == repo_info.get("default_branch"):
                raise PermissionError("Direct writes to the repository default branch are forbidden.")
            if len(content.encode("utf-8")) > MAX_WRITE_BYTES:
                raise ValueError("File exceeds the supervisor write limit.")
            current = None
            try:
                current = self._call("repo.read", "GET", f"/repos/{self.repository}/contents/{quote(path, safe='/')}?ref={quote(branch, safe='')}")
            except Exception as exc:
                if "404" not in str(exc):
                    raise
            payload = {"message": str(arguments["message"])[:200], "content": base64.b64encode(content.encode()).decode(), "branch": branch}
            if current and current.get("sha"):
                payload["sha"] = current["sha"]
            result = self._call(capability, "PUT", f"/repos/{self.repository}/contents/{quote(path, safe='/')}", payload)
            return {"path": path, "branch": branch, "commit_sha": result.get("commit", {}).get("sha")}
        if name == "delete_repository_file":
            path = safe_repo_path(str(arguments["path"]))
            branch = str(arguments["branch"]).strip()
            if not re.fullmatch(r"[A-Za-z0-9._/-]{1,180}", branch):
                raise ValueError("A valid task branch name is required.")
            if branch in {"main", "master"}:
                raise PermissionError("Deleting files from the default branch is forbidden.")
            if self.allowed_branch and branch != self.allowed_branch:
                raise PermissionError("Specialists may delete files only on the supervisor-assigned task branch.")
            repo_info = self._call("repo.read", "GET", f"/repos/{self.repository}")
            if branch == repo_info.get("default_branch"):
                raise PermissionError("Deleting files from the repository default branch is forbidden.")
            protected = (
                path in {"AGENTS.md", "docs/agent-setup.md"}
                or any(path == prefix or path.startswith(prefix + "/") for prefix in (".github", ".ai", "scripts/agent"))
            )
            if protected and self.control_plane is None and "supervisor.config.write" not in self.granted_capabilities:
                raise PermissionError("Protected supervisor files require supervisor.config.write.")
            current = self._call("repo.read", "GET", f"/repos/{self.repository}/contents/{quote(path, safe='/')}?ref={quote(branch, safe='')}")
            result = self._call(capability, "DELETE", f"/repos/{self.repository}/contents/{quote(path, safe='/')}", {
                "message": str(arguments["message"])[:200],
                "sha": current["sha"],
                "branch": branch,
            })
            return {"deleted": path, "branch": branch, "commit_sha": result.get("commit", {}).get("sha")}
        if name == "delete_task_branch":
            branch = str(arguments["branch"]).strip()
            if not re.fullmatch(r"[A-Za-z0-9._/-]{1,180}", branch) or branch in {"main", "master"}:
                raise PermissionError("The default branch cannot be deleted.")
            if self.allowed_branch and branch == self.allowed_branch:
                raise PermissionError("The active task branch cannot be deleted before publication.")
            repo_info = self._call("repo.read", "GET", f"/repos/{self.repository}")
            if branch == repo_info.get("default_branch"):
                raise PermissionError("The repository default branch cannot be deleted.")
            self._call(capability, "DELETE", f"/repos/{self.repository}/git/refs/heads/{quote(branch, safe='/')}")
            return {"deleted_branch": branch}
        if name == "list_pull_requests":
            state = str(arguments["state"])
            if state not in {"open", "closed", "all"}:
                raise ValueError("state must be open, closed, or all.")
            result = self._call(capability, "GET", f"/repos/{self.repository}/pulls?state={state}&per_page=100")
            return {"pull_requests": [{k: p.get(k) for k in ("number", "title", "state", "draft", "html_url", "head", "base", "user")} for p in result]}
        if name == "read_pull_request":
            number = int(arguments["number"])
            pr = self._call(capability, "GET", f"/repos/{self.repository}/pulls/{number}")
            files = self._call(capability, "GET", f"/repos/{self.repository}/pulls/{number}/files?per_page=100")
            return {"pull_request": pr, "files": files}
        if name == "update_pull_request":
            number = int(arguments["number"])
            fields = arguments.get("fields")
            allowed = {"title", "body", "state", "base", "maintainer_can_modify"}
            if not isinstance(fields, dict) or not fields or set(fields) - allowed:
                raise PermissionError("Only supported pull request fields may be updated.")
            if "state" in fields and fields["state"] not in {"open", "closed"}:
                raise ValueError("Pull request state must be open or closed; merge is not available.")
            result = self._call(capability, "PATCH", f"/repos/{self.repository}/pulls/{number}", fields)
            return {"number": result.get("number"), "state": result.get("state"), "draft": result.get("draft"), "html_url": result.get("html_url")}
        if name == "submit_pull_request_review":
            number = int(arguments["number"])
            event = str(arguments["event"])
            if event not in {"APPROVE", "REQUEST_CHANGES", "COMMENT"}:
                raise ValueError("Unsupported pull request review event.")
            result = self._call(capability, "POST", f"/repos/{self.repository}/pulls/{number}/reviews", {
                "event": event,
                "body": str(arguments.get("body", ""))[:60000],
            })
            return {"review_id": result.get("id"), "state": result.get("state"), "html_url": result.get("html_url")}
        if name == "create_pull_request_comment":
            number = int(arguments["number"])
            result = self._call(capability, "POST", f"/repos/{self.repository}/issues/{number}/comments", {
                "body": str(arguments["body"])[:60000]
            })
            return {"comment_id": result.get("id"), "html_url": result.get("html_url")}
        if name == "create_pull_request":
            head, base = str(arguments["head"]), str(arguments["base"])
            if not head or not base or base == head:
                raise ValueError("Distinct head and base branches are required.")
            if self.allowed_branch and head == self.allowed_branch:
                raise PermissionError("The workflow creates the draft PR for its assigned task branch after checks.")
            result = self._call(capability, "POST", f"/repos/{self.repository}/pulls", {"head": head, "base": base, "title": str(arguments["title"])[:240], "body": str(arguments["body"])[:60000], "draft": True})
            return {"number": result.get("number"), "url": result.get("html_url"), "draft": result.get("draft")}
        if name == "list_workflows":
            result = self._call(capability, "GET", f"/repos/{self.repository}/actions/workflows?per_page=100")
            return {"workflows": [{k: w.get(k) for k in ("id", "name", "path", "state", "html_url")} for w in result.get("workflows", [])]}
        if name == "list_action_secrets":
            result = self._call(capability, "GET", f"/repos/{self.repository}/actions/secrets?per_page=100")
            return {
                "total_count": result.get("total_count"),
                "secrets": [{k: s.get(k) for k in ("name", "created_at", "updated_at")} for s in result.get("secrets", [])],
                "values_exposed": False,
            }
        if name == "list_check_runs":
            ref = str(arguments["ref"]).strip()
            if not ref:
                raise ValueError("A commit, branch, or ref is required.")
            result = self._call(capability, "GET", f"/repos/{self.repository}/commits/{quote(ref, safe='')}/check-runs?per_page=100")
            return {"total_count": result.get("total_count"), "check_runs": [{k: item.get(k) for k in ("id", "name", "status", "conclusion", "html_url", "started_at", "completed_at")} for item in result.get("check_runs", [])]}
        if name == "list_workflow_runs":
            branch = str(arguments["branch"]).strip()
            per_page = max(1, min(int(arguments.get("per_page", 20)), 100))
            result = self._call(capability, "GET", f"/repos/{self.repository}/actions/runs?branch={quote(branch, safe='')}&per_page={per_page}")
            return {"workflow_runs": [{k: r.get(k) for k in ("id", "name", "event", "status", "conclusion", "head_branch", "head_sha", "html_url", "created_at", "updated_at")} for r in result.get("workflow_runs", [])]}
        if name == "read_workflow_run":
            run_id = int(arguments["run_id"])
            run = self._call(capability, "GET", f"/repos/{self.repository}/actions/runs/{run_id}")
            jobs = self._call(capability, "GET", f"/repos/{self.repository}/actions/runs/{run_id}/jobs?per_page=100")
            return {"run": run, "jobs": jobs.get("jobs", [])}
        if name == "rerun_workflow":
            run_id = int(arguments["run_id"])
            self._call(capability, "POST", f"/repos/{self.repository}/actions/runs/{run_id}/rerun")
            return {"rerun_requested": True, "run_id": run_id}
        if name == "cancel_workflow_run":
            run_id = int(arguments["run_id"])
            self._call(capability, "POST", f"/repos/{self.repository}/actions/runs/{run_id}/cancel")
            return {"cancel_requested": True, "run_id": run_id}
        if name == "dispatch_workflow":
            workflow = str(arguments["workflow_id"]).strip()
            ref = str(arguments["ref"]).strip()
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", workflow) or not ref:
                raise ValueError("A valid workflow ID and ref are required.")
            payload = {"ref": ref, "inputs": arguments.get("inputs", {})}
            self._call(capability, "POST", f"/repos/{self.repository}/actions/workflows/{workflow}/dispatches", payload)
            return {"dispatched": True, "workflow_id": workflow, "ref": ref}
        if name == "read_repository_settings":
            result = self._call(capability, "GET", f"/repos/{self.repository}")
            return {k: result.get(k) for k in ("full_name", "private", "visibility", "default_branch", "archived", "disabled", "has_issues", "has_projects", "has_wiki", "allow_squash_merge", "allow_merge_commit", "allow_rebase_merge", "delete_branch_on_merge", "permissions")}
        if name == "update_repository_settings":
            allowed = {"description", "homepage", "private", "has_issues", "has_projects", "has_wiki", "allow_squash_merge", "allow_merge_commit", "allow_rebase_merge", "delete_branch_on_merge", "archived"}
            settings = arguments.get("settings")
            if not isinstance(settings, dict) or not settings or set(settings) - allowed:
                raise PermissionError("Only documented repository settings fields may be changed.")
            result = self._call(capability, "PATCH", f"/repos/{self.repository}", settings)
            return {"updated": True, "settings": {k: result.get(k) for k in settings}}
        if name == "read_branch_protection":
            branch = str(arguments["branch"]).strip()
            if not re.fullmatch(r"[A-Za-z0-9._/-]{1,180}", branch):
                raise ValueError("A valid branch name is required.")
            result = self._call(capability, "GET", f"/repos/{self.repository}/branches/{quote(branch, safe='/')}/protection")
            return result
        if name == "update_branch_protection":
            branch = str(arguments["branch"]).strip()
            if not branch:
                raise ValueError("A branch name is required.")
            protection = arguments.get("protection")
            if not isinstance(protection, dict):
                raise ValueError("Protection settings must be an object.")
            if not re.fullmatch(r"[A-Za-z0-9._/-]{1,180}", branch):
                raise ValueError("A valid branch name is required.")
            result = self._call(capability, "PUT", f"/repos/{self.repository}/branches/{quote(branch, safe='/')}/protection", protection)
            return {"updated": True, "branch": branch, "protection": result}
        if name == "list_repository_rulesets":
            try:
                result = self._call(capability, "GET", f"/repos/{self.repository}/rulesets?per_page=100")
            except Exception as exc:
                if not _is_rulesets_plan_restriction(exc):
                    raise
                return {
                    "rulesets": [],
                    "availability": "unavailable",
                    "reason": "github_plan_restriction",
                    "verification": "NOT VERIFIED",
                    "message": (
                        "GitHub denied repository-rulesets access because this private repository's "
                        "current plan does not include the feature. This is not an App permission "
                        "failure. Continue other checks; do not infer that no rulesets exist."
                    ),
                    "fallback": (
                        "Try read_branch_protection for each relevant branch. If GitHub also "
                        "restricts that endpoint, record protection as NOT VERIFIED."
                    ),
                }
            return {"rulesets": result, "availability": "available", "verification": "PASS"}
        if name == "read_repository_ruleset":
            ruleset_id = int(arguments["ruleset_id"])
            try:
                result = self._call(capability, "GET", f"/repos/{self.repository}/rulesets/{ruleset_id}")
            except Exception as exc:
                if not _is_rulesets_plan_restriction(exc):
                    raise
                return {
                    "ruleset_id": ruleset_id,
                    "availability": "unavailable",
                    "reason": "github_plan_restriction",
                    "verification": "NOT VERIFIED",
                    "message": (
                        "GitHub denied repository-rulesets access because this private repository's "
                        "current plan does not include the feature. Do not infer that the ruleset "
                        "does not exist."
                    ),
                }
            return result
        if name == "create_repository_ruleset":
            ruleset = arguments.get("ruleset")
            if not isinstance(ruleset, dict):
                raise ValueError("ruleset must be an object.")
            return self._call(capability, "POST", f"/repos/{self.repository}/rulesets", ruleset)
        if name == "update_repository_ruleset":
            ruleset_id = int(arguments["ruleset_id"])
            ruleset = arguments.get("ruleset")
            if not isinstance(ruleset, dict):
                raise ValueError("ruleset must be an object.")
            return self._call(capability, "PUT", f"/repos/{self.repository}/rulesets/{ruleset_id}", ruleset)
        if name == "delete_repository_ruleset":
            ruleset_id = int(arguments["ruleset_id"])
            self._call(capability, "DELETE", f"/repos/{self.repository}/rulesets/{ruleset_id}")
            return {"deleted_ruleset_id": ruleset_id}
        if name == "disable_pages":
            self._call(capability, "DELETE", f"/repos/{self.repository}/pages")
            return {"pages_disabled": True}
        if name == "read_pages_configuration":
            return self._call(capability, "GET", f"/repos/{self.repository}/pages")
        if name == "update_pages_configuration":
            configuration = arguments.get("configuration")
            allowed = {"build_type", "source", "cname", "https_enforced"}
            if not isinstance(configuration, dict) or not configuration or set(configuration) - allowed:
                raise PermissionError("Only supported GitHub Pages configuration fields may be changed.")
            return self._call(capability, "PUT", f"/repos/{self.repository}/pages", configuration)
        if name == "list_deployments":
            environment = str(arguments.get("environment", "")).strip()
            query = f"?environment={quote(environment, safe='')}" if environment else ""
            result = self._call(capability, "GET", f"/repos/{self.repository}/deployments{query}&per_page=100" if query else f"/repos/{self.repository}/deployments?per_page=100")
            return {"deployments": [{k: item.get(k) for k in ("id", "ref", "sha", "task", "environment", "description", "created_at", "updated_at")} for item in result]}
        if name == "create_deployment":
            ref = str(arguments["ref"]).strip()
            environment = str(arguments["environment"]).strip()
            if not ref or not environment:
                raise ValueError("A deployment ref and environment are required.")
            payload = {
                "ref": ref,
                "environment": environment,
                "description": str(arguments.get("description", ""))[:140],
                "required_contexts": arguments.get("required_contexts", []),
                "auto_merge": False,
            }
            result = self._call(capability, "POST", f"/repos/{self.repository}/deployments", payload)
            return {"deployment_id": result.get("id"), "environment": result.get("environment"), "sha": result.get("sha")}
        if name == "create_deployment_status":
            deployment_id = int(arguments["deployment_id"])
            state = str(arguments["state"])
            allowed = {"error", "failure", "inactive", "in_progress", "queued", "pending", "success"}
            if state not in allowed:
                raise ValueError("Unsupported deployment state.")
            payload = {"state": state, "description": str(arguments.get("description", ""))[:140]}
            if arguments.get("environment_url"):
                payload["environment_url"] = str(arguments["environment_url"])
            result = self._call(capability, "POST", f"/repos/{self.repository}/deployments/{deployment_id}/statuses", payload)
            return {"status_id": result.get("id"), "state": result.get("state"), "environment_url": result.get("environment_url")}
        if name == "list_environments":
            per_page = max(1, min(int(arguments.get("per_page", 100)), 100))
            result = self._call(capability, "GET", f"/repos/{self.repository}/environments?per_page={per_page}")
            return {"total_count": result.get("total_count"), "environments": result.get("environments", [])}
        if name == "update_environment":
            environment = str(arguments["environment"]).strip()
            configuration = arguments.get("configuration")
            allowed = {"wait_timer", "prevent_self_review", "reviewers", "deployment_branch_policy"}
            if not environment or not isinstance(configuration, dict) or set(configuration) - allowed:
                raise PermissionError("Only supported deployment-environment settings may be changed.")
            result = self._call(capability, "PUT", f"/repos/{self.repository}/environments/{quote(environment, safe='')}", configuration)
            return {"environment": result.get("name"), "protection_rules": result.get("protection_rules"), "deployment_branch_policy": result.get("deployment_branch_policy")}
        if name == "delete_environment":
            environment = str(arguments["environment"]).strip()
            if not environment:
                raise ValueError("An environment name is required.")
            self._call(capability, "DELETE", f"/repos/{self.repository}/environments/{quote(environment, safe='')}")
            return {"deleted_environment": environment}
        if name == "list_secret_scanning_alerts":
            state = str(arguments.get("state", "open")).strip()
            if state not in {"open", "resolved"}:
                raise ValueError("Unsupported secret-scanning alert state.")
            per_page = max(1, min(int(arguments.get("per_page", 100)), 100))
            result = self._call(capability, "GET", f"/repos/{self.repository}/secret-scanning/alerts?state={state}&per_page={per_page}")
            return {"alerts": [{k: item.get(k) for k in ("number", "state", "secret_type", "resolution", "created_at", "updated_at", "html_url", "locations_url")} for item in result], "secret_values_exposed": False}
        if name == "update_secret_scanning_alert":
            number = int(arguments["number"])
            state = str(arguments["state"])
            if state not in {"open", "resolved"}:
                raise ValueError("Unsupported secret-scanning alert state.")
            payload = {"state": state}
            if state == "resolved":
                resolution = str(arguments.get("resolution", ""))
                if resolution not in {"false_positive", "wont_fix", "revoked", "used_in_tests", "pattern_edited"}:
                    raise ValueError("A valid resolution is required when resolving a secret-scanning alert.")
                payload["resolution"] = resolution
            result = self._call(capability, "PATCH", f"/repos/{self.repository}/secret-scanning/alerts/{number}", payload)
            return {"number": result.get("number"), "state": result.get("state"), "resolution": result.get("resolution"), "secret_values_exposed": False}
        if name == "list_code_scanning_alerts":
            state = str(arguments.get("state", "open")).strip()
            if state not in {"open", "dismissed", "fixed"}:
                raise ValueError("Unsupported code-scanning alert state.")
            per_page = max(1, min(int(arguments.get("per_page", 100)), 100))
            result = self._call(capability, "GET", f"/repos/{self.repository}/code-scanning/alerts?state={state}&per_page={per_page}")
            return {"alerts": [{k: item.get(k) for k in ("number", "state", "rule", "tool", "created_at", "updated_at", "html_url", "most_recent_instance")} for item in result]}
        if name == "update_code_scanning_alert":
            number = int(arguments["number"])
            state = str(arguments["state"])
            if state not in {"open", "dismissed"}:
                raise ValueError("Unsupported code-scanning alert state.")
            payload = {"state": state}
            if state == "dismissed":
                reason = str(arguments.get("dismissed_reason", ""))
                if reason not in {"false positive", "won't fix", "used in tests", "not applicable"}:
                    raise ValueError("A valid dismissal reason is required.")
                payload["dismissed_reason"] = reason
                if arguments.get("dismissed_comment"):
                    payload["dismissed_comment"] = str(arguments["dismissed_comment"])[:280]
            result = self._call(capability, "PATCH", f"/repos/{self.repository}/code-scanning/alerts/{number}", payload)
            return {"number": result.get("number"), "state": result.get("state"), "dismissed_reason": result.get("dismissed_reason")}
        if name == "list_dependabot_alerts":
            state = str(arguments.get("state", "open")).strip()
            if state not in {"open", "dismissed", "fixed"}:
                raise ValueError("Unsupported Dependabot alert state.")
            per_page = max(1, min(int(arguments.get("per_page", 100)), 100))
            result = self._call(capability, "GET", f"/repos/{self.repository}/dependabot/alerts?state={state}&per_page={per_page}")
            return {"alerts": [{k: item.get(k) for k in ("number", "state", "dependency", "security_advisory", "security_vulnerability", "created_at", "updated_at", "html_url")} for item in result]}
        if name == "update_dependabot_alert":
            number = int(arguments["number"])
            state = str(arguments["state"])
            if state not in {"open", "dismissed"}:
                raise ValueError("Unsupported Dependabot alert state.")
            payload = {"state": state}
            if state == "dismissed":
                reason = str(arguments.get("dismissed_reason", ""))
                if reason not in {"fix_started", "inaccurate", "no_bandwidth", "not_used", "tolerable_risk"}:
                    raise ValueError("A valid dismissal reason is required.")
                payload["dismissed_reason"] = reason
                if arguments.get("dismissed_comment"):
                    payload["dismissed_comment"] = str(arguments["dismissed_comment"])[:280]
            result = self._call(capability, "PATCH", f"/repos/{self.repository}/dependabot/alerts/{number}", payload)
            return {"number": result.get("number"), "state": result.get("state"), "dismissed_reason": result.get("dismissed_reason")}
        if name == "list_commit_statuses":
            ref = str(arguments["ref"]).strip()
            result = self._call(capability, "GET", f"/repos/{self.repository}/commits/{quote(ref, safe='')}/statuses?per_page=100")
            return {"statuses": [{k: item.get(k) for k in ("state", "context", "description", "target_url", "created_at", "updated_at")} for item in result]}
        if name == "create_commit_status":
            sha = str(arguments["sha"]).strip()
            state = str(arguments["state"])
            if not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha) or state not in {"error", "failure", "pending", "success"}:
                raise ValueError("A valid commit SHA and status state are required.")
            payload = {"state": state, "context": str(arguments["context"])[:200], "description": str(arguments.get("description", ""))[:140]}
            if arguments.get("target_url"):
                payload["target_url"] = str(arguments["target_url"])
            result = self._call(capability, "POST", f"/repos/{self.repository}/statuses/{sha}", payload)
            return {"status_id": result.get("id"), "state": result.get("state"), "context": result.get("context")}
        if name == "list_collaborators":
            result = self._call(capability, "GET", f"/repos/{self.repository}/collaborators?per_page=100")
            return {"collaborators": [{k: c.get(k) for k in ("login", "permissions", "role_name")} for c in result]}
        if name == "remove_collaborator":
            username = str(arguments["username"]).strip()
            if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", username):
                raise ValueError("A valid GitHub username is required.")
            if username.lower() == self.owner.lower():
                raise PermissionError("The repository owner cannot be removed.")
            self._call(capability, "DELETE", f"/repos/{self.repository}/collaborators/{username}")
            return {"removed": True, "username": username}
        if name == "update_collaborator_permission":
            username = str(arguments["username"]).strip()
            permission = str(arguments["permission"]).strip()
            if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", username) or permission not in {"pull", "triage", "push", "maintain", "admin"}:
                raise ValueError("A valid username and permission are required.")
            result = self._call(capability, "PUT", f"/repos/{self.repository}/collaborators/{username}", {"permission": permission})
            return {"invitation_sent": True, "username": username, "permission": permission, "result": result}
        if name == "list_repository_projects":
            query = """query($owner:String!,$name:String!){repository(owner:$owner,name:$name){projectsV2(first:100){nodes{id title number url closed updatedAt}}}}"""
            data = self._graphql(capability, query, {"owner": self.owner, "name": self.name})
            projects = ((data.get("repository") or {}).get("projectsV2") or {}).get("nodes") or []
            return {"projects": projects}
        if name == "create_repository_project":
            title = str(arguments["title"]).strip()
            if not title:
                raise ValueError("A project title is required.")
            query = """mutation($input:CreateProjectV2Input!){createProjectV2(input:$input){projectV2{id title number url}}}"""
            data = self._graphql(capability, query, {"input": {
                "ownerId": self._graphql("projects.read", "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){owner{id}}}", {"owner": self.owner, "name": self.name}).get("repository", {}).get("owner", {}).get("id"),
                "title": title[:240],
            }})
            return {"project": (data.get("createProjectV2") or {}).get("projectV2")}
        if name == "update_repository_project":
            project_id = str(arguments["project_id"]).strip()
            fields = {key: arguments[key] for key in ("title", "short_description", "closed") if key in arguments}
            if not project_id or not fields:
                raise ValueError("A project ID and at least one update field are required.")
            mapping = {"short_description": "shortDescription"}
            fields = {mapping.get(key, key): value for key, value in fields.items()}
            query = """mutation($input:UpdateProjectV2Input!){updateProjectV2(input:$input){projectV2{id title shortDescription closed url}}}"""
            data = self._graphql(capability, query, {"input": {"projectId": project_id, **fields}})
            return {"project": (data.get("updateProjectV2") or {}).get("projectV2")}
        if name == "delete_repository_project":
            project_id = str(arguments["project_id"]).strip()
            if not project_id:
                raise ValueError("A project ID is required.")
            query = """mutation($input:DeleteProjectV2Input!){deleteProjectV2(input:$input){deletedProjectId}}"""
            data = self._graphql(capability, query, {"input": {"projectId": project_id}})
            return {"deleted_project_id": (data.get("deleteProjectV2") or {}).get("deletedProjectId")}
        if name == "add_item_to_repository_project":
            project_id = str(arguments["project_id"]).strip()
            content_id = str(arguments["content_id"]).strip()
            if not project_id or not content_id:
                raise ValueError("Project and issue/PR node IDs are required.")
            query = """mutation($input:AddProjectV2ItemByIdInput!){addProjectV2ItemById(input:$input){item{id}}}"""
            data = self._graphql(capability, query, {"input": {"projectId": project_id, "contentId": content_id}})
            return {"item": (data.get("addProjectV2ItemById") or {}).get("item")}
        if name == "list_repository_discussions":
            first = max(1, min(int(arguments.get("first", 30)), 100))
            query = """query($owner:String!,$name:String!,$first:Int!){repository(owner:$owner,name:$name){discussions(first:$first,orderBy:{field:UPDATED_AT,direction:DESC}){nodes{ id number title body url createdAt updatedAt category{name} }}}}"""
            data = self._graphql(capability, query, {"owner": self.owner, "name": self.name, "first": first})
            nodes = ((data.get("repository") or {}).get("discussions") or {}).get("nodes") or []
            return {"discussions": nodes}
        if name == "list_discussion_categories":
            query = """query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id discussionCategories(first:100){nodes{id name description emoji isAnswerable}}}}"""
            data = self._graphql(capability, query, {"owner": self.owner, "name": self.name})
            repository = data.get("repository") or {}
            categories = (repository.get("discussionCategories") or {}).get("nodes") or []
            return {"repository_id": repository.get("id"), "categories": categories}
        if name == "read_discussion":
            number = int(arguments["number"])
            query = """query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){discussion(number:$number){id number title body url createdAt updatedAt category{name} comments(first:100){nodes{author{login} body createdAt url}}}}}"""
            data = self._graphql(capability, query, {"owner": self.owner, "name": self.name, "number": number})
            return {"discussion": (data.get("repository") or {}).get("discussion")}
        if name == "create_discussion":
            category_id = str(arguments["category_id"]).strip()
            title = str(arguments["title"]).strip()
            body = str(arguments["body"])
            if not category_id or not title:
                raise ValueError("A discussion category ID and title are required.")
            query = """mutation($input:CreateDiscussionInput!){createDiscussion(input:$input){discussion{id number title url}}}"""
            data = self._graphql(capability, query, {"input": {
                "repositoryId": self._graphql("discussions.read", "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){id}}", {"owner": self.owner, "name": self.name}).get("repository", {}).get("id"),
                "categoryId": category_id,
                "title": title[:240],
                "body": body[:60000],
            }})
            return {"discussion": (data.get("createDiscussion") or {}).get("discussion")}
        if name == "comment_on_discussion":
            discussion_id = str(arguments["discussion_id"]).strip()
            if not discussion_id:
                raise ValueError("A discussion node ID is required.")
            query = """mutation($input:AddDiscussionCommentInput!){addDiscussionComment(input:$input){comment{id body url createdAt}}}"""
            data = self._graphql(capability, query, {"input": {"discussionId": discussion_id, "body": str(arguments["body"])[:60000]}})
            return {"comment": (data.get("addDiscussionComment") or {}).get("comment")}
        if name == "list_issues":
            state = str(arguments["state"])
            if state not in {"open", "closed", "all"}:
                raise ValueError("state must be open, closed, or all.")
            result = self._call(capability, "GET", f"/repos/{self.repository}/issues?state={state}&per_page=100")
            return {"issues": [{k: i.get(k) for k in ("number", "title", "state", "html_url", "labels", "assignees")} for i in result if "pull_request" not in i]}
        if name == "update_issue":
            number = int(arguments["number"])
            fields = arguments.get("fields")
            allowed = {"title", "body", "state", "state_reason", "labels", "assignees", "milestone"}
            if not isinstance(fields, dict) or not fields or set(fields) - allowed:
                raise PermissionError("Only supported issue fields may be updated.")
            if "state" in fields and fields["state"] not in {"open", "closed"}:
                raise ValueError("Issue state must be open or closed.")
            result = self._call(capability, "PATCH", f"/repos/{self.repository}/issues/{number}", fields)
            return {"number": result.get("number"), "state": result.get("state"), "html_url": result.get("html_url")}
        if name == "list_releases":
            result = self._call(capability, "GET", f"/repos/{self.repository}/releases?per_page=100")
            return {"releases": [{k: item.get(k) for k in ("id", "tag_name", "name", "draft", "prerelease", "html_url", "published_at")} for item in result]}
        if name == "read_release":
            release_id = int(arguments["release_id"])
            return self._call(capability, "GET", f"/repos/{self.repository}/releases/{release_id}")
        if name == "update_release":
            release_id = int(arguments["release_id"])
            fields = arguments.get("fields")
            allowed = {"name", "body", "draft", "prerelease", "make_latest"}
            if not isinstance(fields, dict) or not fields or set(fields) - allowed:
                raise PermissionError("Only supported release fields may be updated.")
            result = self._call(capability, "PATCH", f"/repos/{self.repository}/releases/{release_id}", fields)
            return {"release_id": result.get("id"), "name": result.get("name"), "html_url": result.get("html_url")}
        if name == "delete_release":
            release_id = int(arguments["release_id"])
            self._call(capability, "DELETE", f"/repos/{self.repository}/releases/{release_id}")
            return {"deleted_release_id": release_id, "tag_deleted": False}
        if name == "create_issue":
            result = self._call(capability, "POST", f"/repos/{self.repository}/issues", {"title": str(arguments["title"])[:240], "body": str(arguments["body"])[:60000]})
            return {"number": result.get("number"), "url": result.get("html_url")}
        if name == "create_release":
            tag = str(arguments["tag_name"]).strip()
            if not tag:
                raise ValueError("An existing release tag is required.")
            payload = {"tag_name": tag, "name": str(arguments["name"])[:240], "body": str(arguments["body"])[:60000], "draft": bool(arguments.get("draft", True)), "prerelease": bool(arguments.get("prerelease", False))}
            result = self._call(capability, "POST", f"/repos/{self.repository}/releases", payload)
            return {"id": result.get("id"), "url": result.get("html_url"), "tag_name": result.get("tag_name")}
        raise PermissionError("Operation is not implemented.")
        
    @staticmethod
    def _safe_listing_path(path: str) -> bool:
        try:
            safe_repo_path(path)
            return True
        except (ValueError, PermissionError):
            return False
