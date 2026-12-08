"""Data contracts for sentence-by-sentence citation grounding and free-energy refusal."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class GroundingError(ValueError):
    """Raised when grounding thresholds, logits, or checklist inputs are invalid."""


@dataclass(frozen=True)
class SoftmaxCalibration:
    """Shifted LogSumExp calibration probabilities and Helmholtz free energy."""

    temperature: float
    logits: tuple[float, ...]
    probabilities: tuple[float, ...]
    log_sum_exp: float
    free_energy: float
    top_confidence: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize calibration diagnostics."""
        return {
            "temperature": round(self.temperature, 6),
            "logits": [round(x, 6) for x in self.logits],
            "probabilities": [round(p, 8) for p in self.probabilities],
            "log_sum_exp": round(self.log_sum_exp, 8),
            "free_energy": round(self.free_energy, 8),
            "top_confidence": round(self.top_confidence, 8),
        }


@dataclass(frozen=True)
class GroundedSentence:
    """Verification outcome for a single sentence inside a furnace control checklist."""

    sentence_index: int
    text: str
    cited_doc_ids: tuple[str, ...]
    numeric_tokens: tuple[str, ...]
    lexical_overlap: float
    numeric_verified: bool
    is_grounded: bool
    failure_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize sentence grounding verdict."""
        return {
            "sentence_index": self.sentence_index,
            "text": self.text,
            "cited_doc_ids": list(self.cited_doc_ids),
            "numeric_tokens": list(self.numeric_tokens),
            "lexical_overlap": round(self.lexical_overlap, 4),
            "numeric_verified": self.numeric_verified,
            "is_grounded": self.is_grounded,
            "failure_reason": self.failure_reason,
        }


@dataclass(frozen=True)
class GroundingReport:
    """Final grounding decision (APPROVE or REFUSE) with checklist and calibration metrics."""

    decision: str
    refusal_reason: str | None
    checklist_sentences: tuple[GroundedSentence, ...]
    cited_doc_ids: tuple[str, ...]
    grounding_ratio: float
    calibration: SoftmaxCalibration
    checklist_text: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize grounding report for API responses and audit ledger."""
        return {
            "decision": self.decision,
            "refusal_reason": self.refusal_reason,
            "grounding_ratio": round(self.grounding_ratio, 4),
            "cited_doc_ids": list(self.cited_doc_ids),
            "checklist_text": self.checklist_text,
            "checklist_sentences": [s.to_dict() for s in self.checklist_sentences],
            "calibration": self.calibration.to_dict(),
        }
