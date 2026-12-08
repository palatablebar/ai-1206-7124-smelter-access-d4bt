"""Data contracts for dual-path BM25 + process-vector RRF clause fusion."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class FusionError(ValueError):
    """Raised when retrieval configuration, scaling factors, or batch masks are invalid."""


@dataclass(frozen=True)
class BatchQueryItem:
    """Single padded or unpadded query item inside a mixed-length retrieval batch."""

    query_id: str
    terms: tuple[str, ...]
    valid_mask: tuple[bool, ...] | None = None
    slots: dict[str, Any] = field(default_factory=dict)

    def unmasked_terms(self, pad_token: str = "__PAD__") -> tuple[str, ...]:
        """Extract strictly valid query terms while dropping padding sentinels."""
        if self.valid_mask is not None:
            if len(self.valid_mask) != len(self.terms):
                raise FusionError(
                    f"Query {self.query_id} valid_mask length ({len(self.valid_mask)}) "
                    f"!= terms length ({len(self.terms)})"
                )
            return tuple(
                term
                for term, keep in zip(self.terms, self.valid_mask)
                if keep and term and term != pad_token
            )
        return tuple(term for term in self.terms if term and term != pad_token)


@dataclass(frozen=True)
class FusedClauseHit:
    """Ranked flash smelter SOP clause hit with dual-path scores and RRF rank score."""

    doc_id: str
    clause_code: str
    title: str
    revision_id: str
    classification: str
    content: str
    parameters: dict[str, Any]
    bm25_score: float
    vector_score: float
    bm25_rank: int
    vector_rank: int
    rrf_score: float
    fused_rank: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize clause hit with dual-path ranks and RRF score."""
        return {
            "doc_id": self.doc_id,
            "clause_code": self.clause_code,
            "title": self.title,
            "revision_id": self.revision_id,
            "classification": self.classification,
            "content": self.content,
            "parameters": dict(self.parameters),
            "bm25_score": round(self.bm25_score, 8),
            "vector_score": round(self.vector_score, 8),
            "bm25_rank": self.bm25_rank,
            "vector_rank": self.vector_rank,
            "rrf_score": round(self.rrf_score, 8),
            "fused_rank": self.fused_rank,
        }


@dataclass(frozen=True)
class FusionResult:
    """Ranked fusion output for a single query."""

    query_id: str
    candidate_pool_size: int
    hits: tuple[FusedClauseHit, ...]
    raw_rrf_scores: tuple[float, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize fusion result payload."""
        return {
            "query_id": self.query_id,
            "candidate_pool_size": self.candidate_pool_size,
            "hit_count": len(self.hits),
            "hits": [hit.to_dict() for hit in self.hits],
        }
