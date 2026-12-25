"""Task-scoped capability grants for delegated LINGUA LEARNING agents.

The supervisor may grant any capability implemented by the trusted GitHub operation
broker. Model providers never receive the App private key or supervisor token.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass
from typing import Iterable

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


# This is the operation surface implemented by the broker, not a role-based ceiling.
# New typed broker capabilities become delegable automatically when added here.
SUPERVISOR_CAPABILITIES = frozenset({
    "repo.discover", "repo.read", "repo.write", "repo.delete_file",
    "branch.create", "branch.update", "branch.delete",
    "pull_request.create", "pull_request.read", "pull_request.review",
    "checks.read", "checks.run",
    "workflow.read", "workflow.dispatch", "actions.secrets.read",
    "repository.settings.read", "repository.settings.write", "supervisor.config.write",
    "collaborators.read", "collaborators.manage",
    "releases.read", "releases.write",
    "issues.read", "issues.write",
    "discussions.read", "discussions.write",
    "projects.read", "projects.write",
    "deployments.read", "deployments.write",
    "environments.read", "environments.write",
    "secret_scanning.read", "secret_scanning.write",
    "code_scanning.read", "code_scanning.write",
    "dependabot.read", "dependabot.write",
    "pages.read", "pages.write",
    "statuses.read", "statuses.write",
})


@dataclass(frozen=True)
class TaskGrant:
    grant_id: str
    task_id: str
    agent_id: str
    role: str
    capabilities: frozenset[str]
    expires_at: int
    route_id: str | None
    signature: str

    def public_record(self) -> dict[str, object]:
        return {
            "grant_id": self.grant_id,
            "task_id": self.task_id,
            "agent_id": self.agent_id,
            "role": self.role,
            "capabilities": sorted(self.capabilities),
            "expires_at": self.expires_at,
            "route_id": self.route_id,
        }

    def to_wire(self) -> dict[str, object]:
        return {**self.public_record(), "signature": self.signature}

    @classmethod
    def from_wire(cls, payload: dict[str, object]) -> "TaskGrant":
        return cls(
            grant_id=str(payload["grant_id"]),
            task_id=str(payload["task_id"]),
            agent_id=str(payload["agent_id"]),
            role=str(payload["role"]),
            capabilities=frozenset(str(item) for item in payload["capabilities"]),
            expires_at=int(payload["expires_at"]),
            route_id=str(payload["route_id"]) if payload.get("route_id") is not None else None,
            signature=str(payload["signature"]),
        )


class PermissionBroker:
    """Issues, validates, expires, and revokes in-process delegated capabilities."""

    def __init__(
        self,
        signing_key: str,
        *,
        supervisor_id: str = "central-supervisor",
        allowed_capabilities: Iterable[str] | None = None,
    ) -> None:
        if len(signing_key) < 32:
            raise ValueError("PERMISSION_SIGNING_KEY must contain at least 32 characters.")
        seed = hashlib.sha256(signing_key.encode("utf-8")).digest()
        self._private_key = Ed25519PrivateKey.from_private_bytes(seed)
        self._public_key = self._private_key.public_key()
        self.supervisor_id = supervisor_id
        self.allowed_capabilities = frozenset(
            SUPERVISOR_CAPABILITIES if allowed_capabilities is None else allowed_capabilities
        )
        self._revoked: set[str] = set()
        self.audit: list[dict[str, object]] = []

    @property
    def public_key(self) -> str:
        raw = self._public_key.public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return base64.urlsafe_b64encode(raw).decode("ascii")

    def _signature(self, payload: dict[str, object]) -> str:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        signature = self._private_key.sign(encoded)
        return base64.urlsafe_b64encode(signature).decode("ascii")

    @staticmethod
    def verify_signature(grant: TaskGrant, public_key: str) -> bool:
        encoded = json.dumps(grant.public_record(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        try:
            key_bytes = base64.urlsafe_b64decode(public_key.encode("ascii"))
            signature = base64.urlsafe_b64decode(grant.signature.encode("ascii"))
            Ed25519PublicKey.from_public_bytes(key_bytes).verify(signature, encoded)
            return True
        except Exception:
            return False

    def issue(
        self,
        *,
        task_id: str,
        agent_id: str,
        role: str,
        capabilities: Iterable[str],
        ttl_seconds: int = 1800,
        work_type: str = "implementation",
        route_id: str | None = None,
    ) -> TaskGrant:
        if not task_id.strip() or not agent_id.strip():
            raise ValueError("task_id and agent_id are required.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,63}", role.strip()):
            raise ValueError("A short descriptive specialist role label is required.")
        requested = frozenset(capabilities)
        unknown = requested - self.allowed_capabilities
        if unknown:
            raise PermissionError(
                "Requested capability is not supported by the installed broker: "
                + ", ".join(sorted(unknown))
            )
        normalized_work_type = work_type.strip().lower()
        blocked_common = {"repo.write", "repo.delete_file", "workflow.dispatch",
                          "repository.settings.write", "supervisor.config.write",
                          "collaborators.manage", "releases.write", "issues.write",
                          "discussions.write", "projects.write", "deployments.write",
                          "environments.write", "secret_scanning.write", "code_scanning.write",
                          "dependabot.write", "pages.write", "statuses.write"}
        blocked = set(blocked_common)
        if normalized_work_type in {"review", "security_audit", "inspection", "research", "testing"}:
            blocked.update(cap for cap in requested if cap.startswith("branch."))
        if normalized_work_type in {"review", "security_audit", "inspection", "research"}:
            blocked.add("checks.run")
        if requested & blocked:
            raise PermissionError("Work-type capability ceiling rejected: " + ", ".join(sorted(requested & blocked)))
        if not isinstance(work_type, str) or not work_type.strip():
            raise ValueError("work_type is required.")
        if route_id is not None and (not isinstance(route_id, str) or not route_id.strip()):
            raise ValueError("route_id must be a non-empty string when provided.")
        if (
            not isinstance(ttl_seconds, int)
            or isinstance(ttl_seconds, bool)
            or not 1 <= ttl_seconds <= 3600
        ):
            raise ValueError("Grant lifetime must be an integer between 1 and 3600 seconds.")
        payload: dict[str, object] = {
            "grant_id": secrets.token_urlsafe(18),
            "task_id": task_id,
            "agent_id": agent_id,
            "role": role,
            "capabilities": sorted(requested),
            "expires_at": int(time.time()) + ttl_seconds,
            "route_id": route_id,
        }
        grant = TaskGrant(
            grant_id=str(payload["grant_id"]),
            task_id=task_id,
            agent_id=agent_id,
            role=role,
            capabilities=requested,
            expires_at=int(payload["expires_at"]),
            route_id=route_id,
            signature=self._signature(payload),
        )
        self.audit.append({"event": "grant_issued", **grant.public_record()})
        return grant

    def authorize(self, grant: TaskGrant, *, agent_id: str, capability: str) -> bool:
        valid = (
            grant.grant_id not in self._revoked
            and self.verify_signature(grant, self.public_key)
            and grant.agent_id == agent_id
            and int(time.time()) < grant.expires_at
            and capability in grant.capabilities
        )
        self.audit.append({
            "event": "capability_check",
            "grant_id": grant.grant_id,
            "agent_id": agent_id,
            "capability": capability,
            "allowed": valid,
        })
        return valid

    def revoke(self, grant: TaskGrant, *, actor: str = "central-supervisor") -> None:
        if actor != self.supervisor_id:
            raise PermissionError("Only the central supervisor may revoke delegated grants.")
        self._revoked.add(grant.grant_id)
        self.audit.append({
            "event": "grant_revoked",
            "grant_id": grant.grant_id,
            "task_id": grant.task_id,
            "agent_id": grant.agent_id,
            "actor": actor,
            "revoked_at": int(time.time()),
        })

    def revoke_task(self, task_id: str, grants: Iterable[TaskGrant]) -> int:
        count = 0
        for grant in grants:
            if grant.task_id == task_id and grant.grant_id not in self._revoked:
                self.revoke(grant)
                count += 1
        return count
