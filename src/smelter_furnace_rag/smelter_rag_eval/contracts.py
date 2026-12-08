"""Data contracts for offline furnace RAG recall, MRR, and faithfulness evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class EvalError(ValueError):
    """Raised when evaluation datasets or cutoff parameters are malformed."""


@dataclass(frozen=True)
class EvalCaseInput:
    """Single offline evaluation case with predicted ranking and grounding outcome."""

    case_id: str
    relevant_doc_ids: tuple[str, ...]
    retrieved_doc_ids: tuple[str, ...]
    permitted_pool_size: int
    decision: str
    cited_doc_ids: tuple[str, ...] = field(default_factory=tuple)
    grounding_ratio: float = 0.0
    expected_decision: str = "APPROVE"
    revoked_or_blocked_doc_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize evaluation case input."""
        return {
            "case_id": self.case_id,
            "relevant_doc_ids": list(self.relevant_doc_ids),
            "retrieved_doc_ids": list(self.retrieved_doc_ids),
            "permitted_pool_size": self.permitted_pool_size,
            "decision": self.decision,
            "cited_doc_ids": list(self.cited_doc_ids),
            "grounding_ratio": self.grounding_ratio,
            "expected_decision": self.expected_decision,
            "revoked_or_blocked_doc_ids": list(self.revoked_or_blocked_doc_ids),
        }


@dataclass(frozen=True)
class CaseEvalOutcome:
    """Evaluated per-case bucket classification and retrieval/faithfulness metrics."""

    case_id: str
    bucket_type: str
    recall_at_k: float | None
    reciprocal_rank: float | None
    faithfulness: float
    leaked_forbidden_cites: tuple[str, ...]
    decision_matched: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize per-case evaluation verdict."""
        return {
            "case_id": self.case_id,
            "bucket_type": self.bucket_type,
            "recall_at_k": round(self.recall_at_k, 4) if self.recall_at_k is not None else None,
            "reciprocal_rank": round(self.reciprocal_rank, 4) if self.reciprocal_rank is not None else None,
            "faithfulness": round(self.faithfulness, 4),
            "leaked_forbidden_cites": list(self.leaked_forbidden_cites),
            "decision_matched": self.decision_matched,
        }


@dataclass(frozen=True)
class EvalSummary:
    """Aggregated offline RAG metrics separating standard, empty-relevant, and ACL-empty cases."""

    k: int
    total_cases: int
    standard_cases: int
    empty_relevant_cases: int
    acl_empty_pool_cases: int
    mean_recall_at_k: float | None
    mean_mrr: float | None
    mean_citation_faithfulness: float
    ood_refusal_accuracy: float | None
    acl_block_accuracy: float | None
    zero_leakage_rate: float
    case_outcomes: tuple[CaseEvalOutcome, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize offline evaluation report."""
        return {
            "k": self.k,
            "total_cases": self.total_cases,
            "standard_cases": self.standard_cases,
            "empty_relevant_cases": self.empty_relevant_cases,
            "acl_empty_pool_cases": self.acl_empty_pool_cases,
            "mean_recall_at_k": round(self.mean_recall_at_k, 4) if self.mean_recall_at_k is not None else None,
            "mean_mrr": round(self.mean_mrr, 4) if self.mean_mrr is not None else None,
            "mean_citation_faithfulness": round(self.mean_citation_faithfulness, 4),
            "ood_refusal_accuracy": round(self.ood_refusal_accuracy, 4) if self.ood_refusal_accuracy is not None else None,
            "acl_block_accuracy": round(self.acl_block_accuracy, 4) if self.acl_block_accuracy is not None else None,
            "zero_leakage_rate": round(self.zero_leakage_rate, 4),
            "case_outcomes": [item.to_dict() for item in self.case_outcomes],
        }
