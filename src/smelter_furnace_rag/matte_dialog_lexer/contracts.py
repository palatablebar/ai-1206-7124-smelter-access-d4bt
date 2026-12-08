"""Data contracts for multi-turn copper flash furnace dialog lexing and slot extraction."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class DialogLexerError(ValueError):
    """Raised when dialog inputs are empty, malformed, or contain invalid turn types."""


@dataclass(frozen=True)
class DialogTurn:
    """Represents a single turn in a duty foreman multi-turn furnace inquiry."""

    turn_index: int
    speaker: str
    raw_text: str
    clean_text: str
    char_base: int
    byte_base: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize turn metadata for diagnostics and trace inspection."""
        return {
            "turn_index": self.turn_index,
            "speaker": self.speaker,
            "raw_text": self.raw_text,
            "clean_text": self.clean_text,
            "char_base": self.char_base,
            "byte_base": self.byte_base,
        }


@dataclass(frozen=True)
class TokenSpan:
    """Token with exact character and UTF-8 byte offsets into the raw dialog buffer."""

    token: str
    normalized: str
    kind: str
    turn_index: int
    char_start: int
    char_end: int
    byte_start: int
    byte_end: int
    raw_slice: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize token span with character and UTF-8 byte coordinates."""
        return {
            "token": self.token,
            "normalized": self.normalized,
            "kind": self.kind,
            "turn_index": self.turn_index,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "byte_start": self.byte_start,
            "byte_end": self.byte_end,
            "raw_slice": self.raw_slice,
        }


@dataclass(frozen=True)
class DialogSlotContext:
    """Structured process parameters carried across multi-turn smelter queries."""

    furnace_unit: str | None = None
    matte_grade_pct: float | None = None
    oxygen_conc_ratio: float | None = None
    slag_sio2_fe_ratio: float | None = None
    shaft_temp_c: float | None = None
    requested_topics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Convert extracted process parameter slots into a JSON-friendly dictionary."""
        return {
            "furnace_unit": self.furnace_unit,
            "matte_grade_pct": self.matte_grade_pct,
            "oxygen_conc_ratio": self.oxygen_conc_ratio,
            "slag_sio2_fe_ratio": self.slag_sio2_fe_ratio,
            "shaft_temp_c": self.shaft_temp_c,
            "requested_topics": list(self.requested_topics),
        }


@dataclass(frozen=True)
class LexedDialog:
    """Complete lexed output for a single or multi-turn foreman dialog."""

    raw_combined: str
    clean_combined: str
    stripped_cf_count: int
    nfkc_changed_count: int
    turns: tuple[DialogTurn, ...]
    tokens: tuple[TokenSpan, ...]
    slots: DialogSlotContext

    def normalized_terms(self) -> list[str]:
        """Return ordered normalized query terms excluding pure punctuation."""
        return [tok.normalized for tok in self.tokens if tok.kind != "punct"]

    def to_dict(self) -> dict[str, Any]:
        """Serialize full lexed dialog structure."""
        return {
            "raw_combined": self.raw_combined,
            "clean_combined": self.clean_combined,
            "stripped_cf_count": self.stripped_cf_count,
            "nfkc_changed_count": self.nfkc_changed_count,
            "turns": [t.to_dict() for t in self.turns],
            "tokens": [tok.to_dict() for tok in self.tokens],
            "slots": self.slots.to_dict(),
        }
