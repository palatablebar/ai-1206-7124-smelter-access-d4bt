"""BM25 and process-parameter cosine dual-path RRF clause retriever with batch invariance."""

from __future__ import annotations

from .contracts import (
    BatchQueryItem,
    FusedClauseHit,
    FusionError,
    FusionResult,
)
from .service import SlagClauseFuserService

__all__ = [
    "BatchQueryItem",
    "FusedClauseHit",
    "FusionError",
    "FusionResult",
    "SlagClauseFuserService",
]
