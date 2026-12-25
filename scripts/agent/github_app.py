"""GitHub App token broker for the Gemini Helium control plane.

The App's installed permissions are the hard ceiling. Per-task installation tokens
are requested with a smaller permission subset and are never sent to model providers.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any


API = "https://api.github.com"

SUPERVISOR_APP_PERMISSIONS = {
    "actions": "write",
    "administration": "write",
    "checks": "write",
    "contents": "write",
    "deployments": "write",
    "environments": "write",
    "discussions": "write",
    "issues": "write",
    "metadata": "read",
    "pages": "write",
    "pull_requests": "write",
    "repository_projects": "write",
    "statuses": "write",
    "secret_scanning_alerts": "write",
    "security_events": "write",
    "vulnerability_alerts": "write",
    "workflows": "write",
}

# Local runner capabilities are enforced by the trusted process and do not need
# GitHub API permissions in the delegated installation token.
LOCAL_ONLY_CAPABILITIES = frozenset({"checks.run"})

CAPABILITY_TO_APP_PERMISSION = {
    "repo.discover": {"contents": "read", "metadata": "read"},
    "repo.read": {"contents": "read", "metadata": "read"},
    "repo.write": {"contents": "write", "metadata": "read"},
    "repo.delete_file": {"contents": "write", "metadata": "read"},
    "branch.create": {"contents": "write", "metadata": "read"},
    "branch.update": {"contents": "write", "metadata": "read"},
    "branch.delete": {"contents": "write", "metadata": "read"},
    "pull_request.read": {"pull_requests": "read", "metadata": "read"},
    "pull_request.review": {"pull_requests": "write", "metadata": "read"},
    "pull_request.create": {"pull_requests": "write", "contents": "write", "metadata": "read"},
    "checks.read": {"checks": "read", "metadata": "read"},
    "workflow.read": {"actions": "read", "metadata": "read"},
    "workflow.dispatch": {"actions": "write", "workflows": "write", "metadata": "read"},
    "actions.secrets.read": {"actions": "read", "metadata": "read"},
    "deployments.read": {"deployments": "read", "metadata": "read"},
    "deployments.write": {"deployments": "write", "metadata": "read"},
    "environments.read": {"environments": "read", "metadata": "read"},
    "environments.write": {"environments": "write", "metadata": "read"},
    "secret_scanning.read": {"secret_scanning_alerts": "read", "metadata": "read"},
    "secret_scanning.write": {"secret_scanning_alerts": "write", "metadata": "read"},
    "code_scanning.read": {"security_events": "read", "metadata": "read"},
    "code_scanning.write": {"security_events": "write", "metadata": "read"},
    "dependabot.read": {"vulnerability_alerts": "read", "metadata": "read"},
    "dependabot.write": {"vulnerability_alerts": "write", "metadata": "read"},
    "pages.read": {"pages": "read", "metadata": "read"},
    "pages.write": {"pages": "write", "metadata": "read"},
    "statuses.read": {"statuses": "read", "metadata": "read"},
    "statuses.write": {"statuses": "write", "metadata": "read"},
    "repository.settings.read": {"administration": "read", "metadata": "read"},
    "repository.settings.write": {"administration": "write", "metadata": "read"},
    "supervisor.config.write": {"contents": "write", "workflows": "write", "metadata": "read"},
    "collaborators.read": {"administration": "read", "metadata": "read"},
    "collaborators.manage": {"administration": "write", "metadata": "read"},
    "releases.read": {"contents": "read", "metadata": "read"},
    "releases.write": {"contents": "write", "metadata": "read"},
    "issues.read": {"issues": "read", "metadata": "read"},
    "issues.write": {"issues": "write", "metadata": "read"},
    "discussions.read": {"discussions": "read", "metadata": "read"},
    "discussions.write": {"discussions": "write", "metadata": "read"},
    "projects.read": {"repository_projects": "read", "metadata": "read"},
    "projects.write": {"repository_projects": "write", "metadata": "read"},
}


class GitHubAppError(RuntimeError):
    pass


class GitHubAppTokenBroker:
    def __init__(
        self,
        *,
        app_id: str,
        private_key: str,
        installation_id: str,
        api_base: str = API,
    ) -> None:
        if not app_id.strip().isdigit() or not installation_id.strip().isdigit() or "-----BEGIN " not in private_key or "PRIVATE KEY-----" not in private_key:
            raise GitHubAppError("Invalid GitHub App credentials: SUPERVISOR_APP_ID and SUPERVISOR_APP_INSTALLATION_ID must be numeric, and SUPERVISOR_APP_PRIVATE_KEY must contain a PEM private key. Secret values are not displayed.")
        self.app_id = app_id.strip()
        self.private_key = private_key.replace("\\n", "\n")
        self.installation_id = installation_id.strip()
        self.api_base = api_base.rstrip("/")
        self._pending_revocations: set[str] = set()
        # Track tokens returned by GitHub so token classification uses issuance
        # provenance rather than assuming every three-segment value is an App JWT.
        self._installation_tokens: set[str] = set()

    @classmethod
    def from_environment(cls) -> "GitHubAppTokenBroker":
        required = ("SUPERVISOR_APP_ID", "SUPERVISOR_APP_INSTALLATION_ID", "SUPERVISOR_APP_PRIVATE_KEY")
        missing = [name for name in required if not os.environ.get(name, "").strip()]
        if missing:
            raise GitHubAppError("Missing required GitHub App credential(s): " + ", ".join(missing) + ". Configure these repository or organization secrets; values are never displayed.")
        try:
            return cls(
                app_id=os.environ["SUPERVISOR_APP_ID"],
                private_key=os.environ["SUPERVISOR_APP_PRIVATE_KEY"],
                installation_id=os.environ["SUPERVISOR_APP_INSTALLATION_ID"],
            )
        except (KeyError, ValueError) as exc:
            raise GitHubAppError("Invalid GitHub App credentials. Verify SUPERVISOR_APP_ID, SUPERVISOR_APP_INSTALLATION_ID, and SUPERVISOR_APP_PRIVATE_KEY formats; secret values are not displayed.") from exc

    def _app_jwt(self) -> str:
        try:
            import jwt
        except ImportError as exc:
            raise GitHubAppError("PyJWT[crypto] is required for GitHub App authentication.") from exc
        now = int(time.time())
        try:
            return jwt.encode(
                {"iat": now - 30, "exp": now + 8 * 60, "iss": self.app_id},
                self.private_key,
                algorithm="RS256",
            )
        except Exception as exc:
            raise GitHubAppError("Unable to authenticate the GitHub App: verify SUPERVISOR_APP_ID and the SUPERVISOR_APP_PRIVATE_KEY format and key validity. Secret values are not displayed.") from exc

    def _require_app_jwt(self, token: str, *, operation: str) -> str:
        """Require an App JWT and reject known installation tokens on /app endpoints."""
        if (
            not isinstance(token, str) or not token.strip()
            or token.count(".") != 2
            or token in self._installation_tokens
        ):
            raise GitHubAppError(
                f"{operation} requires a GitHub App JWT for /app endpoints."
            )
        return token

    def _require_installation_token(self, token: str, *, operation: str) -> str:
        """Reject App JWT-shaped credentials unless GitHub issued them as installation tokens."""
        if (
            not isinstance(token, str) or not token.strip()
            or (token.count(".") == 2 and token not in self._installation_tokens)
        ):
            raise GitHubAppError(
                f"{operation} requires a repository-scoped installation token; "
                "App JWTs cannot authenticate repository endpoints."
            )
        return token

    def _request(self, method: str, path: str, token: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        # GitHub App endpoints and repository endpoints use different credentials.
        # Keep the rule at the HTTP boundary so every caller is covered.
        if path.startswith("/app/"):
            self._require_app_jwt(token, operation=f"{method.upper()} {path}")
        elif path.startswith("/repos/"):
            self._require_installation_token(token, operation=f"{method.upper()} {path}")
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            self.api_base + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "LINGUA-LEARNING-Gemini-Helium",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:800]
            if path.startswith("/app/") and exc.code in {401, 404}:
                raise GitHubAppError("GitHub rejected GitHub App authentication or installation lookup. Verify SUPERVISOR_APP_ID, SUPERVISOR_APP_INSTALLATION_ID, and SUPERVISOR_APP_PRIVATE_KEY, and confirm the installation belongs to this App. Secret values are not displayed.") from exc
            raise GitHubAppError(f"GitHub App API returned HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise GitHubAppError(f"GitHub App API connection failed: {exc.reason}") from exc

    def installed_permissions(self) -> dict[str, str]:
        """Read the App installation permission ceiling without exposing credentials."""
        installation = self._request(
            "GET",
            f"/app/installations/{self.installation_id}",
            self._app_jwt(),
        )
        permissions = installation.get("permissions")
        if not isinstance(permissions, dict):
            raise GitHubAppError("GitHub did not return the installation permission manifest.")
        return {str(name): str(level) for name, level in permissions.items()}

    @staticmethod
    def _permission_level_satisfies(actual: str | None, required: str) -> bool:
        levels = {"read": 1, "write": 2, "admin": 3}
        return levels.get(actual or "", 0) >= levels[required]

    def _verify_effective_permissions(
        self, effective: dict[str, str], requested: dict[str, str]
    ) -> None:
        insufficient = {
            name: level for name, level in requested.items()
            if not self._permission_level_satisfies(effective.get(name), level)
        }
        unexpected = set(effective) - set(requested) - {"metadata"}
        if effective.get("metadata") not in {None, "read"}:
            insufficient["metadata"] = "read"
        if insufficient or unexpected:
            raise GitHubAppError(
                "GitHub returned an installation token with an unexpected permission scope: "
                + ", ".join(
                    [*(f"{name}:{level}" for name, level in insufficient.items()),
                     *(f"{name}:unexpected" for name in sorted(unexpected))]
                )
            )

    def mint_installation_token(
        self, permissions: dict[str, str], repository_ids: list[int] | None = None,
        repository_names: list[str] | None = None,
    ) -> dict[str, Any]:
        if (repository_ids is None) == (repository_names is None):
            raise ValueError("Exactly one repository restriction (repository_ids or repository_names) is required.")
        if repository_ids is not None and len(repository_ids) != 1:
            raise ValueError("Installation tokens must be restricted to exactly one repository ID.")
        if repository_names is not None and (len(repository_names) != 1 or not repository_names[0].strip() or "/" in repository_names[0]):
            raise ValueError("Installation tokens must be restricted to exactly one repository name (without owner/).")
        installed = self.installed_permissions()
        if not permissions or set(permissions) - set(installed):
            raise PermissionError("Requested GitHub permissions exceed the owner-installed App permissions.")
        for name, level in permissions.items():
            if level not in {"read", "write"}:
                raise ValueError(f"Invalid permission level for {name}.")
            if not self._permission_level_satisfies(installed.get(name), level):
                raise PermissionError(f"The owner-installed App permission does not allow {name}:{level}.")

        requested = dict(permissions)
        result = self._request(
            "POST",
            f"/app/installations/{self.installation_id}/access_tokens",
            self._app_jwt(),
            {**({"permissions": requested} if requested else {}),
             **({"repository_ids": repository_ids} if repository_ids is not None else {}),
             **({"repositories": repository_names} if repository_names is not None else {})},
        )
        token = result.get("token")
        if not token:
            raise GitHubAppError("GitHub did not return an installation token.")
        effective = result.get("permissions") or {}
        if repository_ids is not None or repository_names is not None:
            returned = result.get("repositories") or []
            returned_ids = {int(item.get("id")) for item in returned if isinstance(item, dict) and item.get("id") is not None}
            returned_names = {str(item.get("name", "")).casefold() for item in returned if isinstance(item, dict)}
            scope_matches = (repository_ids is not None and returned_ids == set(repository_ids)) or (repository_names is not None and returned_names == {repository_names[0].casefold()})
            if not scope_matches or len(returned) != 1:
                try:
                    self.revoke_installation_token(token)
                except Exception:
                    self._pending_revocations.add(token)
                raise GitHubAppError("GitHub did not confirm the exact requested repository token restriction.")
        try:
            self._verify_effective_permissions(effective, requested)
        except GitHubAppError:
            try:
                self.revoke_installation_token(token)
            except Exception:
                self._pending_revocations.add(token)
            raise
        self._installation_tokens.add(token)
        return {
            "token": token,
            "expires_at": result.get("expires_at"),
            "permissions": effective,
            "repository_ids": repository_ids,
            "repositories": repository_names,
            "repository_scope_verified": True,
        }

    def repository_id(self, repository: str, installation_token: str) -> int:
        """Resolve a repository ID using an already repository-scoped installation token."""
        result = self._request("GET", f"/repos/{repository}", installation_token)
        if str(result.get("full_name", "")).casefold() != repository.casefold() or not isinstance(result.get("id"), int):
            raise GitHubAppError("GitHub repository metadata did not verify the requested target.")
        return int(result["id"])

    def mint_supervisor_token(self, repository_ids: list[int] | None = None, repository_names: list[str] | None = None) -> dict[str, Any]:
        """Mint the installation's complete owner-approved permission scope.

        The installation manifest is authoritative. The supervisor must not be
        limited by a second, narrower permission list maintained in source code.
        """
        if (repository_ids is None) == (repository_names is None):
            raise ValueError("Exactly one repository restriction (repository_ids or repository_names) is required.")
        if repository_ids is not None and len(repository_ids) != 1:
            raise ValueError("Supervisor tokens must be restricted to exactly one repository ID.")
        if repository_names is not None and (len(repository_names) != 1 or not repository_names[0].strip() or "/" in repository_names[0]):
            raise ValueError("Supervisor tokens must be restricted to exactly one repository name (without owner/).")
        installed = self.installed_permissions()
        if not installed:
            raise GitHubAppError("GitHub App installation returned an empty permission manifest.")
        result = self._request(
            "POST",
            f"/app/installations/{self.installation_id}/access_tokens",
            self._app_jwt(),
            ({**({"repository_ids": repository_ids} if repository_ids is not None else {}), **({"repositories": repository_names} if repository_names is not None else {})}),
        )
        token = result.get("token")
        if not token:
            raise GitHubAppError("GitHub did not return a supervisor installation token.")
        if repository_ids is not None or repository_names is not None:
            returned = result.get("repositories") or []
            returned_ids = {int(item.get("id")) for item in returned if isinstance(item, dict) and item.get("id") is not None}
            returned_names = {str(item.get("name", "")).casefold() for item in returned if isinstance(item, dict)}
            scope_matches = (repository_ids is not None and returned_ids == set(repository_ids)) or (repository_names is not None and returned_names == {repository_names[0].casefold()})
            if not scope_matches or len(returned) != 1:
                try:
                    self.revoke_installation_token(token)
                except Exception:
                    self._pending_revocations.add(token)
                raise GitHubAppError("GitHub did not confirm the exact requested supervisor repository restriction.")
        effective = {str(name): str(level) for name, level in (result.get("permissions") or {}).items()}
        try:
            self._verify_effective_permissions(effective, installed)
        except GitHubAppError:
            try:
                self.revoke_installation_token(token)
            except Exception:
                self._pending_revocations.add(token)
            raise
        self._installation_tokens.add(token)
        return {
            "token": token,
            "expires_at": result.get("expires_at"),
            "permissions": effective,
            "repository_ids": repository_ids,
            "repositories": repository_names,
            "repository_scope_verified": True,
        }

    def mint_for_capabilities(
        self, capabilities: set[str] | frozenset[str], repository_ids: list[int] | None = None,
        repository_names: list[str] | None = None,
    ) -> dict[str, Any]:
        # Metadata is read-only and required for repository-scoped API calls.
        permissions: dict[str, str] = {"metadata": "read"}
        for capability in capabilities:
            if capability in LOCAL_ONLY_CAPABILITIES:
                continue
            mapping = CAPABILITY_TO_APP_PERMISSION.get(capability)
            if mapping is None:
                raise PermissionError(f"No GitHub App mapping exists for capability {capability}.")
            for name, level in mapping.items():
                if permissions.get(name) != "write":
                    permissions[name] = level
        return self.mint_installation_token(permissions, repository_ids=repository_ids, repository_names=repository_names)

    def request_with_token(
        self,
        token: str,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Perform a GitHub REST operation using an already scoped installation token."""
        if not path.startswith("/") or path.startswith("//") or ".." in path.split("/"):
            raise ValueError("GitHub API path must be an absolute, normalized API path.")
        if not method.isalpha() or method.upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            raise ValueError("Unsupported GitHub HTTP method.")
        return self._request(method.upper(), path, token, payload)

    def verify_repository_access(self, token: str, repository: str) -> dict[str, Any]:
        result = self._request("GET", f"/repos/{repository}", token)
        if result.get("full_name", "").lower() != repository.lower():
            raise GitHubAppError("The GitHub App token did not resolve to the requested repository.")
        return {
            "repository": repository,
            "access_verified": True,
            "default_branch": result.get("default_branch"),
            "visibility": result.get("visibility"),
        }

    def revoke_installation_token(self, token: str) -> None:
        self._request("DELETE", "/installation/token", token)
        self._pending_revocations.discard(token)
        self._installation_tokens.discard(token)

    def retry_pending_revocations(self) -> list[str]:
        """Retry every token whose immediate cleanup failed without exposing token values."""
        failures: list[str] = []
        for token in list(self._pending_revocations):
            try:
                self.revoke_installation_token(token)
            except Exception as exc:
                failures.append(type(exc).__name__)
        return failures
