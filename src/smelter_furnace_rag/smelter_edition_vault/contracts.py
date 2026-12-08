"""Data contracts for optimistic-locked SOP edition publishing, revocation, and cache broadcast."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class EditionValidationError(ValueError):
    """Raised when edition policy or SOP corpus payloads fail structural validation."""


class StaleEditionVersionError(RuntimeError):
    """Raised when expected_version does not match the active edition version in SQLite WAL."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Stale edition submission rejected: expected_version={expected_version}, "
            f"actual_active_version={actual_version}"
        )


@dataclass(frozen=True)
class EditionVersionRecord:
    """Single immutable SOP & ACL edition snapshot stored in SQLite WAL."""

    version: int
    policy_key: str
    config_hash: str
    policy: dict[str, Any]
    corpus: dict[str, Any]
    actor: str
    reason: str
    action: str
    created_at: str

    def to_summary(self) -> dict[str, Any]:
        """Serialize version metadata without duplicating bulky corpus payload."""
        docs = self.corpus.get("documents", [])
        return {
            "version": self.version,
            "policy_key": self.policy_key,
            "config_hash": self.config_hash,
            "actor": self.actor,
            "reason": self.reason,
            "action": self.action,
            "document_count": len(docs) if isinstance(docs, list) else 0,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class EditionState:
    """Active edition state and version audit trail."""

    active_version: int
    config_hash: str
    wal_mode: str
    policy: dict[str, Any]
    corpus: dict[str, Any]
    history: tuple[EditionVersionRecord, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize active edition state and history."""
        return {
            "active_version": self.active_version,
            "config_hash": self.config_hash,
            "wal_mode": self.wal_mode,
            "policy_key": self.policy.get("policy_key", ""),
            "document_count": len(self.corpus.get("documents", [])),
            "history": [rec.to_summary() for rec in self.history],
        }


@dataclass(frozen=True)
class EditionChangeReceipt:
    """Receipt returned after optimistic-locked publish or revision revocation."""

    action: str
    previous_version: int
    new_version: int
    previous_config_hash: str
    new_config_hash: str
    actor: str
    reason: str
    invalidated_modules: tuple[str, ...]
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize edition transition receipt."""
        return {
            "action": self.action,
            "previous_version": self.previous_version,
            "new_version": self.new_version,
            "previous_config_hash": self.previous_config_hash,
            "new_config_hash": self.new_config_hash,
            "actor": self.actor,
            "reason": self.reason,
            "invalidated_modules": list(self.invalidated_modules),
            "created_at": self.created_at,
        }
