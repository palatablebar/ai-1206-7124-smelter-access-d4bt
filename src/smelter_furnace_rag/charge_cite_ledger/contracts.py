"""Data contracts for tamper-evident furnace citation and ACL interception ledger."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class LedgerError(RuntimeError):
    """Raised when ledger recording, chain verification, or atomic export fails."""


@dataclass(frozen=True)
class LedgerEntry:
    """Single immutable SHA-256 hash-chained ledger record."""

    seq_id: int
    entry_id: str
    event_type: str
    config_hash: str
    user_role: str
    workshop_zone: str
    decision: str
    payload: dict[str, Any]
    prev_hash: str
    entry_hash: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize ledger entry."""
        return {
            "seq_id": self.seq_id,
            "entry_id": self.entry_id,
            "event_type": self.event_type,
            "config_hash": self.config_hash,
            "user_role": self.user_role,
            "workshop_zone": self.workshop_zone,
            "decision": self.decision,
            "payload": self.payload,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class ChainVerificationResult:
    """Verification outcome for the complete SHA-256 hash chain."""

    valid: bool
    total_entries: int
    head_hash: str
    broken_at_seq: int | None
    detail: str
    config_hash: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize chain verification diagnostics."""
        return {
            "valid": self.valid,
            "total_entries": self.total_entries,
            "head_hash": self.head_hash,
            "broken_at_seq": self.broken_at_seq,
            "detail": self.detail,
            "config_hash": self.config_hash,
        }
