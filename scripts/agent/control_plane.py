"""Gemini Helium control plane: root authority, delegated grants, and revocation."""
from __future__ import annotations

import json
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
        self.audit_events: list[dict[str, Any]] = []

    def _audit(self, event: str, **fields: Any) -> None:
        record = {"event": event, **fields}
        self.audit_events.append(record)
        print("CONTROL_PLANE_AUDIT " + json.dumps(record, sort_keys=True))

    def _revoke_failed_initialization_token(self, failure: Exception) -> None:
        """Attempt immediate cleanup without hiding the initialization failure."""
        token = self.supervisor_token
        if not token:
            return
        try:
            self.github.revoke_installation_token(token)
        except Exception as cleanup_error:
            # Keep the token in supervisor_token so close() can retry it.
            self._audit(
                "initialization_token_revocation_failed",
                failure_type=type(failure).__name__,
                error_type=type(cleanup_error).__name__,
            )
            self.permissions.audit.append({
                "event": "initialization_token_revocation_failed",
                "failure_type": type(failure).__name__,
                "error_type": type(cleanup_error).__name__,
            })
        else:
            self.supervisor_token = None
            self._audit(
                "initialization_token_revoked_after_failure",
                failure_type=type(failure).__name__,
            )

    def initialize(self) -> dict[str, Any]:
        """Mint the supervisor's maximum configured App token and verify repository access and the effective App permission scope."""
        repository_name = self.repository.rsplit("/", 1)[-1]
        issued = self.github.mint_supervisor_token(repository_names=[repository_name])
        self.supervisor_token = issued["token"]
        effective = issued.get("permissions") or {}
        scope_verified = (
            issued.get("repository_scope_verified") is True
            and issued.get("repositories") == [repository_name]
        )
        if not scope_verified:
            failure = PermissionError(
                "GitHub App did not confirm the exact repository-scoped supervisor token."
            )
            self._revoke_failed_initialization_token(failure)
            raise failure
        if not effective:
            failure = PermissionError("GitHub App returned no effective installation permissions.")
            self._revoke_failed_initialization_token(failure)
            raise failure
        # mint_supervisor_token has already validated GitHub's returned repository
        # restriction. Avoid an additional bootstrap GET /repos request entirely.
        self.repository_access = {
            "repository": self.repository,
            "access_verified": True,
            "repository_scope_verified": True,
            "default_branch": None,
            "visibility": None,
        }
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
        work_type: str = "implementation",
        route_id: str | None = None,
    ) -> TaskGrant:
        grant = self.permissions.issue(
            task_id=task_id,
            agent_id=agent_id,
            role=role,
            capabilities=capabilities,
            ttl_seconds=ttl_seconds,
            work_type=work_type,
            route_id=route_id,
        )
        github_token = None
        try:
            repository_name = self.repository.rsplit("/", 1)[-1]
            github_token = self.github.mint_for_capabilities(
                grant.capabilities, repository_names=[repository_name]
            )["token"]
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

    def revoke(self, grant_id: str) -> bool:
        """Revoke a grant and its GitHub token; retain failed token revocations for retry."""
        delegation = self._delegations.get(grant_id)
        if delegation is None:
            return True
        self.permissions.revoke(delegation.grant)
        if delegation.github_token:
            try:
                self.github.revoke_installation_token(delegation.github_token)
            except Exception as exc:
                self._audit(
                    "delegated_token_revocation_failed",
                    grant_id=grant_id,
                    agent_id=delegation.grant.agent_id,
                    error_type=type(exc).__name__,
                )
                self.permissions.audit.append({
                    "event": "github_token_revocation_failed",
                    "grant_id": grant_id,
                    "agent_id": delegation.grant.agent_id,
                    "error_type": type(exc).__name__,
                })
                return False
        self._delegations.pop(grant_id, None)
        self._audit(
            "delegated_token_revoked",
            grant_id=grant_id,
            agent_id=delegation.grant.agent_id,
        )
        return True

    def close(self) -> list[str]:
        """Attempt every cleanup even if one token revocation fails; return safe warnings."""
        errors: list[str] = []
        for grant_id in list(self._delegations):
            if not self.revoke(grant_id):
                errors.append(f"Delegated token revocation pending retry for grant {grant_id}.")
        if self.supervisor_token:
            try:
                self.github.revoke_installation_token(self.supervisor_token)
            except Exception as exc:
                self._audit("supervisor_token_revocation_failed", error_type=type(exc).__name__)
                errors.append(f"Supervisor token revocation failed ({type(exc).__name__}).")
            else:
                self.supervisor_token = None
                self._audit("supervisor_token_revoked")
        retry_pending = getattr(self.github, "retry_pending_revocations", None)
        if callable(retry_pending):
            pending_errors = retry_pending()
            if pending_errors:
                for error_type in pending_errors:
                    self._audit("pending_token_revocation_failed", error_type=error_type)
                    errors.append(f"Previously failed token revocation remains pending ({error_type}).")
            else:
                self._audit("pending_token_revocations_checked", failures=0)
        if errors:
            print("CREDENTIAL_CLEANUP_INCOMPLETE " + json.dumps({"warnings": errors}, sort_keys=True))
        else:
            print(
                "CREDENTIAL_CLEANUP_VERIFIED "
                + json.dumps({
                    "delegations_remaining": len(self._delegations),
                    "supervisor_token_remaining": self.supervisor_token is not None,
                }, sort_keys=True)
            )
        return errors
