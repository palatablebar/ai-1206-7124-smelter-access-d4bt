"""Lexer service for dirty multi-turn copper flash furnace dialogs."""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Sequence

from .contracts import (
    DialogLexerError,
    DialogSlotContext,
    DialogTurn,
    LexedDialog,
    TokenSpan,
)

SMELTER_DOMAIN_TERMS: tuple[str, ...] = (
    "冰铜品位",
    "氧料比",
    "硅铁比",
    "反应塔",
    "沉淀池",
    "上升烟道",
    "闪速炉",
    "精矿喷嘴",
    "分配风",
    "富氧浓度",
    "磁铁矿",
    "保密配料",
    "熔剂系数",
    "石灰石",
    "含水率",
    "蒸汽干燥机",
    "定量给料机",
    "挂牌上锁",
    "能量隔离",
    "放渣口",
    "渣含铜",
    "泡沫层",
    "高砷高铋",
    "铜精矿",
    "氧枪调节阀",
    "一氧化碳",
    "二氧化硫",
    "水套",
)

_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[.#/_-][A-Za-z0-9]+)*%?")
_UNIT_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|％)?")
_FURNACE_UNIT_RE = re.compile(r"([12])#\s*闪速炉")
_MATTE_RE = re.compile(r"(?:冰铜品位|品位)[^0-9]{0,12}(\d{2}(?:\.\d+)?)\s*%?")
_OXY_RE = re.compile(r"(?:氧料比)[^0-9]{0,12}(\d{2,3}(?:\.\d+)?)\s*(?:nm3/t)?", re.I)
_SLAG_RE = re.compile(r"(?:硅铁比|sio2/fe)[^0-9]{0,12}(0\.\d+|1\.\d+)", re.I)
_TEMP_RE = re.compile(r"(?:反应塔温|塔温|温度)[^0-9]{0,12}(\d{4}(?:\.\d+)?)", re.I)


class MatteDialogLexerService:
    """Normalize dirty foreman utterances and emit tokens with exact char/byte offsets."""

    def __init__(self, domain_terms: Sequence[str] | None = None) -> None:
        terms = tuple(domain_terms) if domain_terms is not None else SMELTER_DOMAIN_TERMS
        self._domain_terms = tuple(sorted(set(terms), key=lambda item: (-len(item), item)))

    @staticmethod
    def _clean_with_alignment(
        raw_text: str,
        char_base: int,
        byte_base: int,
    ) -> tuple[str, list[tuple[int, int, int, int]], int, int]:
        """Strip BOM/Cf chars and apply NFKC per codepoint while preserving raw span maps."""
        clean_chars: list[str] = []
        span_map: list[tuple[int, int, int, int]] = []
        stripped_cf = 0
        nfkc_changed = 0

        running_char = char_base
        running_byte = byte_base
        for ch in raw_text:
            ch_bytes = len(ch.encode("utf-8"))
            char_start = running_char
            char_end = running_char + 1
            byte_start = running_byte
            byte_end = running_byte + ch_bytes
            running_char = char_end
            running_byte = byte_end

            if ch == "\ufeff" or unicodedata.category(ch) == "Cf":
                stripped_cf += 1
                continue

            normalized = unicodedata.normalize("NFKC", ch)
            if normalized != ch:
                nfkc_changed += 1
            if not normalized:
                stripped_cf += 1
                continue

            for out_ch in normalized:
                clean_chars.append(out_ch)
                span_map.append((char_start, char_end, byte_start, byte_end))

        return "".join(clean_chars), span_map, stripped_cf, nfkc_changed

    def _tokenize_clean_segment(
        self,
        clean_text: str,
        span_map: list[tuple[int, int, int, int]],
        raw_combined: str,
        turn_index: int,
    ) -> list[TokenSpan]:
        """Tokenize cleaned text using domain terms, ASCII/numeric spans, and CJK bigrams."""
        tokens: list[TokenSpan] = []
        idx = 0
        length = len(clean_text)

        while idx < length:
            ch = clean_text[idx]
            if ch.isspace():
                idx += 1
                continue

            matched_domain = None
            for term in self._domain_terms:
                if clean_text.startswith(term, idx):
                    matched_domain = term
                    break

            if matched_domain is not None:
                end_idx = idx + len(matched_domain)
                tokens.append(
                    self._build_span(
                        token=matched_domain,
                        normalized=matched_domain.lower(),
                        kind="domain_term",
                        turn_index=turn_index,
                        start_pos=idx,
                        end_pos=end_idx,
                        span_map=span_map,
                        raw_combined=raw_combined,
                    )
                )
                idx = end_idx
                continue

            ascii_match = _ASCII_WORD_RE.match(clean_text, idx)
            if ascii_match:
                end_idx = ascii_match.end()
                piece = ascii_match.group(0)
                kind = "numeric" if any(c.isdigit() for c in piece) else "ascii_term"
                tokens.append(
                    self._build_span(
                        token=piece,
                        normalized=piece.lower(),
                        kind=kind,
                        turn_index=turn_index,
                        start_pos=idx,
                        end_pos=end_idx,
                        span_map=span_map,
                        raw_combined=raw_combined,
                    )
                )
                idx = end_idx
                continue

            if "\u4e00" <= ch <= "\u9fff":
                if idx + 1 < length and "\u4e00" <= clean_text[idx + 1] <= "\u9fff":
                    end_idx = idx + 2
                    piece = clean_text[idx:end_idx]
                    tokens.append(
                        self._build_span(
                            token=piece,
                            normalized=piece,
                            kind="cjk_bigram",
                            turn_index=turn_index,
                            start_pos=idx,
                            end_pos=end_idx,
                            span_map=span_map,
                            raw_combined=raw_combined,
                        )
                    )
                    idx += 1
                else:
                    end_idx = idx + 1
                    tokens.append(
                        self._build_span(
                            token=ch,
                            normalized=ch,
                            kind="cjk_char",
                            turn_index=turn_index,
                            start_pos=idx,
                            end_pos=end_idx,
                            span_map=span_map,
                            raw_combined=raw_combined,
                        )
                    )
                    idx += 1
                continue

            idx += 1

        return tokens

    @staticmethod
    def _build_span(
        token: str,
        normalized: str,
        kind: str,
        turn_index: int,
        start_pos: int,
        end_pos: int,
        span_map: list[tuple[int, int, int, int]],
        raw_combined: str,
    ) -> TokenSpan:
        """Compute exact [char_start, char_end) and [byte_start, byte_end) in raw_combined."""
        char_start = span_map[start_pos][0]
        char_end = span_map[end_pos - 1][1]
        byte_start = span_map[start_pos][2]
        byte_end = span_map[end_pos - 1][3]
        raw_slice = raw_combined[char_start:char_end]
        return TokenSpan(
            token=token,
            normalized=normalized,
            kind=kind,
            turn_index=turn_index,
            char_start=char_start,
            char_end=char_end,
            byte_start=byte_start,
            byte_end=byte_end,
            raw_slice=raw_slice,
        )

    @staticmethod
    def _extract_slots(turns: Sequence[DialogTurn], tokens: Sequence[TokenSpan]) -> DialogSlotContext:
        """Merge smelter operating parameters across multi-turn follow-ups."""
        furnace_unit: str | None = None
        matte_grade: float | None = None
        oxygen_ratio: float | None = None
        slag_ratio: float | None = None
        shaft_temp: float | None = None

        for turn in turns:
            text = turn.clean_text
            unit_match = _FURNACE_UNIT_RE.search(text)
            if unit_match:
                furnace_unit = f"{unit_match.group(1)}#闪速炉"
            matte_match = _MATTE_RE.search(text)
            if matte_match:
                matte_grade = float(matte_match.group(1))
            oxy_match = _OXY_RE.search(text)
            if oxy_match:
                oxygen_ratio = float(oxy_match.group(1))
            slag_match = _SLAG_RE.search(text)
            if slag_match:
                slag_ratio = float(slag_match.group(1))
            temp_match = _TEMP_RE.search(text)
            if temp_match:
                shaft_temp = float(temp_match.group(1))

        topics = tuple(
            dict.fromkeys(tok.normalized for tok in tokens if tok.kind == "domain_term")
        )
        return DialogSlotContext(
            furnace_unit=furnace_unit,
            matte_grade_pct=matte_grade,
            oxygen_conc_ratio=oxygen_ratio,
            slag_sio2_fe_ratio=slag_ratio,
            shaft_temp_c=shaft_temp,
            requested_topics=topics,
        )

    def lex_dialog(self, dialog: str | Sequence[dict[str, Any] | str]) -> LexedDialog:
        """Lex a single query string or multi-turn dialog sequence into TokenSpans and slots."""
        if isinstance(dialog, str):
            raw_turns: list[tuple[str, str]] = [("foreman", dialog)]
        elif isinstance(dialog, Sequence):
            raw_turns = []
            for idx, item in enumerate(dialog):
                if isinstance(item, str):
                    raw_turns.append((f"turn_{idx}", item))
                elif isinstance(item, dict):
                    text = item.get("text") if "text" in item else item.get("utterance")
                    if not isinstance(text, str):
                        raise DialogLexerError(f"Turn {idx} missing string 'text' or 'utterance'")
                    speaker = str(item.get("speaker") or item.get("role") or f"turn_{idx}")
                    raw_turns.append((speaker, text))
                else:
                    raise DialogLexerError(f"Unsupported turn item type at index {idx}")
        else:
            raise DialogLexerError("Dialog must be a string or sequence of turn objects")

        if not raw_turns or all(not text.strip() for _, text in raw_turns):
            raise DialogLexerError("Dialog contains no non-empty utterances")

        separator = "\n"
        sep_bytes = len(separator.encode("utf-8"))
        raw_parts: list[str] = []
        clean_parts: list[str] = []
        parsed_turns: list[DialogTurn] = []
        per_turn_clean: list[tuple[int, str, list[tuple[int, int, int, int]]]] = []

        running_char = 0
        running_byte = 0
        total_cf = 0
        total_nfkc = 0

        for idx, (speaker, raw_text) in enumerate(raw_turns):
            if idx > 0:
                raw_parts.append(separator)
                running_char += 1
                running_byte += sep_bytes
            raw_parts.append(raw_text)
            clean_text, span_map, cf_cnt, nfkc_cnt = self._clean_with_alignment(
                raw_text=raw_text,
                char_base=running_char,
                byte_base=running_byte,
            )
            parsed_turns.append(
                DialogTurn(
                    turn_index=idx,
                    speaker=speaker,
                    raw_text=raw_text,
                    clean_text=clean_text,
                    char_base=running_char,
                    byte_base=running_byte,
                )
            )
            per_turn_clean.append((idx, clean_text, span_map))
            clean_parts.append(clean_text)
            running_char += len(raw_text)
            running_byte += len(raw_text.encode("utf-8"))
            total_cf += cf_cnt
            total_nfkc += nfkc_cnt

        raw_combined = "".join(raw_parts)
        clean_combined = "\n".join(clean_parts)
        all_tokens: list[TokenSpan] = []
        for turn_index, clean_text, span_map in per_turn_clean:
            all_tokens.extend(
                self._tokenize_clean_segment(
                    clean_text=clean_text,
                    span_map=span_map,
                    raw_combined=raw_combined,
                    turn_index=turn_index,
                )
            )

        slots = self._extract_slots(parsed_turns, all_tokens)
        return LexedDialog(
            raw_combined=raw_combined,
            clean_combined=clean_combined,
            stripped_cf_count=total_cf,
            nfkc_changed_count=total_nfkc,
            turns=tuple(parsed_turns),
            tokens=tuple(all_tokens),
            slots=slots,
        )
