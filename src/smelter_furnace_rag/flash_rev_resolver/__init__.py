"""Flash furnace SOP revision DAG resolver with cycle blocking and UTC half-open validity."""

from __future__ import annotations

from .contracts import (
    BlockedRevisionRecord,
    RevisionCycleError,
    RevisionResolveResult,
    RevisionValidationError,
)
from .service import FlashRevResolverService

__all__ = [
    "BlockedRevisionRecord",
    "FlashRevResolverService",
    "RevisionCycleError",
    "RevisionResolveResult",
    "RevisionValidationError",
]
