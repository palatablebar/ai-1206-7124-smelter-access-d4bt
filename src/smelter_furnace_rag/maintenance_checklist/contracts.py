"""Data contracts for contractor-safe maintenance checklist assembly and overreach detection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class MaintenanceChecklistError(ValueError):
    """Raised when maintenance step payloads are malformed or missing required identifiers."""


@dataclass(frozen=True)
class MaintenanceStep:
    """One executable, already ACL-cleared maintenance step that can be issued to a contractor."""

    step_id: str
    doc_id: str
    clause_code: str
    title: str
    instruction: str
    classification: str
    safety_limits: dict[str, Any]
    depends_on_secret: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize an executable step (secret-condition steps never reach this structure)."""
        return {
            "step_id": self.step_id,
            "doc_id": self.doc_id,
            "clause_code": self.clause_code,
            "title": self.title,
            "instruction": self.instruction,
            "classification": self.classification,
            "safety_limits": dict(self.safety_limits),
            "depends_on_secret": self.depends_on_secret,
        }


@dataclass(frozen=True)
class OverreachInterceptRecord:
    """Audit record produced when a follow-up lexically touches a pruned confidential step/doc."""

    target_type: str
    target_id: str
    doc_id: str
    classification: str
    matched_rule_id: str
    matched_terms: tuple[str, ...]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize interception metadata; the secret step text itself is never included."""
        return {
            "target_type": self.target_type,
            "target_id": self.target_id,
            "doc_id": self.doc_id,
            "classification": self.classification,
            "matched_rule_id": self.matched_rule_id,
            "matched_terms": list(self.matched_terms),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class MaintenanceChecklistReport:
    """Issuable public steps plus blocked/intercepted diagnostics for the workflow and ledger."""

    decision: str
    checklist_text: str
    issued_steps: tuple[MaintenanceStep, ...]
    blocked_step_records: tuple[Any, ...]
    overreach_intercepts: tuple[OverreachInterceptRecord, ...]
    touched_overreach: bool
    public_step_count: int
    blocked_step_count: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize the maintenance report for API responses (no secret text is emitted)."""
        return {
            "decision": self.decision,
            "checklist_text": self.checklist_text,
            "issued_steps": [step.to_dict() for step in self.issued_steps],
            "public_step_count": self.public_step_count,
            "blocked_step_count": self.blocked_step_count,
            "blocked_steps": [rec.to_dict() for rec in self.blocked_step_records],
            "touched_overreach": self.touched_overreach,
            "overreach_intercepts": [rec.to_dict() for rec in self.overreach_intercepts],
        }
