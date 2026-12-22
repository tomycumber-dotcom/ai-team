"""Gemini Helium control plane: root authority, delegated grants, and revocation."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from github_app import GitHubAppTokenBroker
from permissions import PermissionBroker, TaskGrant


@dataclass
class ActiveDelegation:
    grant: TaskGrant
    github_token: str | None


class SupervisorControlPlane:
    """Keep GitHub credentials in the supervisor process and broker scoped access."""

    def __init__(self, repository: str) -> None:
        self.repository = repository
        self.permissions = PermissionBroker(os.environ["PERMISSION_SIGNING_KEY"])
        self.github = GitHubAppTokenBroker.from_environment()
        self._delegations: dict[str, ActiveDelegation] = {}
        self.supervisor_token: str | None = None
        self.repository_access: dict[str, Any] | None = None

    def initialize(self) -> dict[str, Any]:
        """Mint the supervisor's maximum configured App token and verify effective admin."""
        issued = self.github.mint_supervisor_token()
        self.supervisor_token = issued["token"]
        required = {
            "administration": "write",
            "contents": "write",
            "pull_requests": "write",
            "actions": "write",
            "workflows": "write",
        }
        effective = issued.get("permissions") or {}
        missing = [
            f"{name}:{level}" for name, level in required.items()
            if effective.get(name) != level
            and not (level == "read" and effective.get(name) == "write")
        ]
        if missing:
            self.github.revoke_installation_token(self.supervisor_token)
            self.supervisor_token = None
            raise PermissionError(
                "GitHub App installation is missing required supervisor permissions: "
                + ", ".join(missing)
            )
        try:
            self.repository_access = self.github.verify_repository_admin(
                self.supervisor_token, self.repository
            )
        except Exception:
            self.github.revoke_installation_token(self.supervisor_token)
            self.supervisor_token = None
            raise
        return {
            **self.repository_access,
            "token_expires_at": issued.get("expires_at"),
            "permissions": effective,
        }

    def delegate(
        self,
        *,
        task_id: str,
        agent_id: str,
        role: str,
        capabilities: set[str],
        ttl_seconds: int = 1800,
    ) -> TaskGrant:
        grant = self.permissions.issue(
            task_id=task_id,
            agent_id=agent_id,
            role=role,
            capabilities=capabilities,
            ttl_seconds=ttl_seconds,
        )
        github_token = None
        try:
            github_token = self.github.mint_for_capabilities(grant.capabilities)["token"]
        except Exception:
            self.permissions.revoke(grant)
            raise
        self._delegations[grant.grant_id] = ActiveDelegation(grant, github_token)
        return grant

    def delegated_token(self, grant_id: str) -> str:
        delegation = self._delegations.get(grant_id)
        if delegation is None or not delegation.github_token:
            raise PermissionError("The delegated GitHub token is unavailable.")
        return delegation.github_token

    def authorize(self, grant_id: str, *, agent_id: str, capability: str) -> str:
        delegation = self._delegations.get(grant_id)
        if delegation is None or not self.permissions.authorize(
            delegation.grant, agent_id=agent_id, capability=capability
        ):
            raise PermissionError("The delegated task grant is missing, expired, or insufficient.")
        if not delegation.github_token:
            raise PermissionError("No GitHub installation token is available for this grant.")
        return delegation.github_token

    def revoke(self, grant_id: str) -> None:
        delegation = self._delegations.pop(grant_id, None)
        if delegation is None:
            return
        self.permissions.revoke(delegation.grant)
        if delegation.github_token:
            self.github.revoke_installation_token(delegation.github_token)

    def close(self) -> None:
        for grant_id in list(self._delegations):
            self.revoke(grant_id)
        if self.supervisor_token:
            self.github.revoke_installation_token(self.supervisor_token)
            self.supervisor_token = None
