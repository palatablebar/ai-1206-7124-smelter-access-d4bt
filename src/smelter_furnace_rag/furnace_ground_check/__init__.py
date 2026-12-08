"""Sentence-level checklist grounding verifier with shifted Softmax calibration and OOD refusal."""

from __future__ import annotations

from .contracts import (
    GroundedSentence,
    GroundingError,
    GroundingReport,
    SoftmaxCalibration,
)
from .service import FurnaceGroundCheckService

__all__ = [
    "FurnaceGroundCheckService",
    "GroundedSentence",
    "GroundingError",
    "GroundingReport",
    "SoftmaxCalibration",
]
