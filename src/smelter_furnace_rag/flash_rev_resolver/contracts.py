"""Data contracts for flash smelter SOP revision DAG resolution and validity checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class RevisionValidationError(ValueError):
    """Raised when revision metadata or UTC validity windows are malformed."""


class RevisionCycleError(ValueError):
    """Raised when a cyclic dependency is detected in the SOP revision DAG."""

    def __init__(self, message: str, cycles: tuple[tuple[str, ...], ...]) -> None:
        self.cycles = cycles
        super().__init__(message)


@dataclass(frozen=True)
class BlockedRevisionRecord:
    """Audit entry for a SOP document blocked by cycle, revocation, supersession, or expiry."""

    doc_id: str
    revision_id: str
    reason_code: str
    detail: str
    effective_start: str
    effective_end: str | None

    def to_dict(self) -> dict[str, Any]:
        """Serialize blocked revision metadata."""
        return {
            "doc_id": self.doc_id,
            "revision_id": self.revision_id,
            "reason_code": self.reason_code,
            "detail": self.detail,
            "effective_start": self.effective_start,
            "effective_end": self.effective_end,
        }


@dataclass(frozen=True)
class RevisionResolveResult:
    """Resolved active SOP documents and blocked revision diagnostics."""

    config_hash: str
    query_utc: str
    active_docs: tuple[dict[str, Any], ...]
    blocked_revisions: tuple[BlockedRevisionRecord, ...]
    detected_cycles: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    superseded_revisions: tuple[str, ...] = field(default_factory=tuple)
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize revision resolution outcome."""
        return {
            "config_hash": self.config_hash,
            "query_utc": self.query_utc,
            "active_doc_ids": [str(doc.get("doc_id", "")) for doc in self.active_docs],
            "active_count": len(self.active_docs),
            "blocked_count": len(self.blocked_revisions),
            "blocked_revisions": [rec.to_dict() for rec in self.blocked_revisions],
            "detected_cycles": [list(cyc) for cyc in self.detected_cycles],
            "superseded_revisions": list(self.superseded_revisions),
            "cache_hit": self.cache_hit,
        }
