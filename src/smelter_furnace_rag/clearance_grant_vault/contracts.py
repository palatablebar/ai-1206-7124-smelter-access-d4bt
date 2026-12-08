"""Data contracts for scoped special-clearance grants over workshop classifications."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class ClearanceGrantError(ValueError):
    """Raised when a clearance grant is malformed, duplicated, or references an unknown scope."""


@dataclass(frozen=True)
class ClearanceGrant:
    """A single special-clearance grant strictly scoped to one operator, one zone, one classification."""

    grant_id: str
    operator_id: str
    user_role: str
    workshop_zone: str
    classification: str
    reason: str
    granted_by: str
    created_at: str
    revoked_at: str | None = None
    revoke_reason: str | None = None

    @property
    def active(self) -> bool:
        """A grant is active only until it has been explicitly revoked."""
        return self.revoked_at is None

    def scope_key(self) -> tuple[str, str, str]:
        """Return the immutable (operator, zone, classification) scope triple."""
        return (self.operator_id, self.workshop_zone, self.classification)

    def to_dict(self) -> dict[str, Any]:
        """Serialize a grant record for administration APIs (never embedded in contractor responses)."""
        return {
            "grant_id": self.grant_id,
            "operator_id": self.operator_id,
            "user_role": self.user_role,
            "workshop_zone": self.workshop_zone,
            "classification": self.classification,
            "reason": self.reason,
            "granted_by": self.granted_by,
            "created_at": self.created_at,
            "revoked_at": self.revoked_at,
            "revoke_reason": self.revoke_reason,
            "active": self.active,
        }


@dataclass(frozen=True)
class ClearanceChangeReceipt:
    """Receipt returned after granting or revoking a scoped clearance."""

    action: str
    grant_id: str
    operator_id: str
    workshop_zone: str
    classification: str
    clearance_version: int
    clearance_hash: str
    actor: str
    reason: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize the clearance change receipt."""
        return {
            "action": self.action,
            "grant_id": self.grant_id,
            "operator_id": self.operator_id,
            "workshop_zone": self.workshop_zone,
            "classification": self.classification,
            "clearance_version": self.clearance_version,
            "clearance_hash": self.clearance_hash,
            "actor": self.actor,
            "reason": self.reason,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class ClearanceState:
    """Monotonic clearance head version and content hash bound to active grants."""

    head_version: int
    clearance_hash: str
    active_grants: tuple[ClearanceGrant, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize clearance state for administration and diagnostics."""
        return {
            "head_version": self.head_version,
            "clearance_hash": self.clearance_hash,
            "active_grant_count": len(self.active_grants),
            "active_grants": [g.to_dict() for g in self.active_grants],
        }
