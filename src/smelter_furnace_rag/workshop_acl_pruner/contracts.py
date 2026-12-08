"""Data contracts for workshop classification ACL rules and pre-retrieval pruning results."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class AclPolicyError(ValueError):
    """Raised when workshop roles, zones, or ACL rule structures are invalid."""


@dataclass(frozen=True)
class WorkshopAccessContext:
    """Identity and workshop zone context for the requesting smelter operator."""

    user_role: str
    workshop_zone: str
    operator_id: str = "anon_operator"
    clearance_overrides: tuple[str, ...] = field(default_factory=tuple)
    trusted_clearance_overrides: tuple[str, ...] = field(default_factory=tuple)

    def normalized(self) -> "WorkshopAccessContext":
        """Validate and normalize role and zone identifiers."""
        role = self.user_role.strip()
        zone = self.workshop_zone.strip()
        if not role:
            raise AclPolicyError("user_role must be non-empty")
        if not zone:
            raise AclPolicyError("workshop_zone must be non-empty")
        if self.clearance_overrides:
            # Request payloads must never be able to self-elevate: only the clearance vault
            # feeds trusted_clearance_overrides inside the workflow orchestrator.
            raise AclPolicyError(
                "clearance_overrides are vault-managed and cannot be supplied directly; "
                "use trusted_clearance_overrides via the clearance grant vault"
            )
        return WorkshopAccessContext(
            user_role=role,
            workshop_zone=zone,
            operator_id=self.operator_id.strip() or "anon_operator",
            clearance_overrides=(),
            trusted_clearance_overrides=tuple(
                sorted({item.strip() for item in self.trusted_clearance_overrides if item.strip()})
            ),
        )


@dataclass(frozen=True)
class AclRule:
    """Explicit priority-ordered workshop allow/deny rule."""

    rule_id: str
    priority: int
    effect: str
    roles: tuple[str, ...]
    classifications: tuple[str, ...]
    zones: tuple[str, ...]
    reason: str

    def sort_key(self) -> tuple[int, int, str]:
        """Deterministic arbitration key: higher priority first, deny beats allow on tie."""
        effect_rank = 2 if self.effect == "deny" else 1
        return (-self.priority, -effect_rank, self.rule_id)

    def matches(self, role: str, classification: str, zone: str) -> bool:
        """Check whether this rule matches the operator role, doc classification, and zone."""
        role_ok = "*" in self.roles or role in self.roles
        cls_ok = "*" in self.classifications or classification in self.classifications
        zone_ok = "*" in self.zones or zone in self.zones
        return role_ok and cls_ok and zone_ok


@dataclass(frozen=True)
class AclBlockedRecord:
    """Audit record for a document pruned prior to retrieval."""

    doc_id: str
    classification: str
    doc_zone: str
    matched_rule_id: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize blocked document audit details."""
        return {
            "doc_id": self.doc_id,
            "classification": self.classification,
            "doc_zone": self.doc_zone,
            "matched_rule_id": self.matched_rule_id,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class AclBlockedStepRecord:
    """Audit record for a confidential maintenance step pruned at step granularity."""

    doc_id: str
    step_id: str
    classification: str
    doc_zone: str
    matched_rule_id: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize blocked step metadata (step secret text is never carried in the record)."""
        return {
            "doc_id": self.doc_id,
            "step_id": self.step_id,
            "classification": self.classification,
            "doc_zone": self.doc_zone,
            "matched_rule_id": self.matched_rule_id,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class AclPruneResult:
    """Output of pre-retrieval ACL pruning bound to a policy config_hash."""

    config_hash: str
    user_role: str
    workshop_zone: str
    permitted_docs: tuple[dict[str, Any], ...]
    blocked_records: tuple[AclBlockedRecord, ...]
    cache_hit: bool
    blocked_steps: tuple[AclBlockedStepRecord, ...] = ()
    applied_clearance_overrides: tuple[str, ...] = ()
    cache_fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize pruning output and audit summary."""
        return {
            "config_hash": self.config_hash,
            "user_role": self.user_role,
            "workshop_zone": self.workshop_zone,
            "permitted_doc_ids": [str(doc.get("doc_id", "")) for doc in self.permitted_docs],
            "permitted_count": len(self.permitted_docs),
            "blocked_count": len(self.blocked_records),
            "blocked_records": [rec.to_dict() for rec in self.blocked_records],
            "blocked_step_count": len(self.blocked_steps),
            "blocked_steps": [rec.to_dict() for rec in self.blocked_steps],
            "applied_clearance_overrides": list(self.applied_clearance_overrides),
            "cache_hit": self.cache_hit,
        }
