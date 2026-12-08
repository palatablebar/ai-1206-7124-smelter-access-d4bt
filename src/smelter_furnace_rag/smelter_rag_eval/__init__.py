"""Offline RAG evaluator distinguishing empty relevant sets and ACL-empty pools."""

from __future__ import annotations

from .contracts import (
    CaseEvalOutcome,
    EvalCaseInput,
    EvalError,
    EvalSummary,
)
from .service import SmelterRagEvalService

__all__ = [
    "CaseEvalOutcome",
    "EvalCaseInput",
    "EvalError",
    "EvalSummary",
    "SmelterRagEvalService",
]
