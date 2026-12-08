"""Multi-turn flash smelter foreman dialog lexer with exact char and UTF-8 byte offsets."""

from __future__ import annotations

from .contracts import (
    DialogLexerError,
    DialogSlotContext,
    DialogTurn,
    LexedDialog,
    TokenSpan,
)
from .service import MatteDialogLexerService

__all__ = [
    "DialogLexerError",
    "DialogSlotContext",
    "DialogTurn",
    "LexedDialog",
    "MatteDialogLexerService",
    "TokenSpan",
]
