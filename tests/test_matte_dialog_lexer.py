"""Unit tests for M1 matte_dialog_lexer."""

from __future__ import annotations

import unittest

from smelter_furnace_rag.matte_dialog_lexer import (
    DialogLexerError,
    MatteDialogLexerService,
)


class TestMatteDialogLexer(unittest.TestCase):
    """Verify dirty character cleaning, NFKC normalization, slot extraction, and exact offsets."""

    def setUp(self) -> None:
        self.lexer = MatteDialogLexerService()

    def test_bom_and_zero_width_cf_preserve_exact_char_and_byte_offsets(self) -> None:
        raw = "\ufeff\u200b１＃闪速炉\u200c冰铜品位\u200d６５．０％，氧料比\u2060１８８\u3000Nm3/t"
        lexed = self.lexer.lex_dialog(raw)
        raw_bytes = lexed.raw_combined.encode("utf-8")

        self.assertGreaterEqual(lexed.stripped_cf_count, 4)
        self.assertGreaterEqual(lexed.nfkc_changed_count, 6)
        self.assertNotIn("\u200b", lexed.clean_combined)
        self.assertNotIn("\ufeff", lexed.clean_combined)
        self.assertGreater(len(lexed.tokens), 0)

        for tok in lexed.tokens:
            self.assertEqual(lexed.raw_combined[tok.char_start : tok.char_end], tok.raw_slice)
            self.assertEqual(
                raw_bytes[tok.byte_start : tok.byte_end].decode("utf-8"),
                tok.raw_slice,
            )

    def test_multiturn_dialog_carries_forward_furnace_slots_and_offsets(self) -> None:
        turns = [
            {"speaker": "foreman", "text": "2#闪速炉反应塔温1310℃有点波动。"},
            {"speaker": "foreman", "text": "那把氧料比调到182 Nm3/t，冰铜品位63.8%，硅铁比0.84行吗？"},
        ]
        lexed = self.lexer.lex_dialog(turns)
        raw_bytes = lexed.raw_combined.encode("utf-8")

        self.assertEqual(len(lexed.turns), 2)
        self.assertEqual(lexed.slots.furnace_unit, "2#闪速炉")
        self.assertAlmostEqual(lexed.slots.matte_grade_pct or 0.0, 63.8)
        self.assertAlmostEqual(lexed.slots.oxygen_conc_ratio or 0.0, 182.0)
        self.assertAlmostEqual(lexed.slots.slag_sio2_fe_ratio or 0.0, 0.84)
        self.assertAlmostEqual(lexed.slots.shaft_temp_c or 0.0, 1310.0)

        turn1_tokens = [t for t in lexed.tokens if t.turn_index == 1]
        self.assertTrue(turn1_tokens)
        for tok in turn1_tokens:
            self.assertEqual(lexed.raw_combined[tok.char_start : tok.char_end], tok.raw_slice)
            self.assertEqual(raw_bytes[tok.byte_start : tok.byte_end].decode("utf-8"), tok.raw_slice)

    def test_fullwidth_digits_and_percent_map_back_to_original_fullwidth_slice(self) -> None:
        raw = "冰铜品位６６．８％"
        lexed = self.lexer.lex_dialog(raw)
        num_tokens = [t for t in lexed.tokens if t.kind == "numeric"]
        self.assertEqual(len(num_tokens), 1)
        tok = num_tokens[0]
        self.assertEqual(tok.normalized, "66.8%")
        self.assertEqual(tok.raw_slice, "６６．８％")
        self.assertEqual(raw[tok.char_start : tok.char_end], "６６．８％")

    def test_domain_terms_extracted_in_requested_topics(self) -> None:
        lexed = self.lexer.lex_dialog("沉淀池渣含铜升高，磁铁矿析出怎么调整硅铁比？")
        self.assertIn("沉淀池", lexed.slots.requested_topics)
        self.assertIn("渣含铜", lexed.slots.requested_topics)
        self.assertIn("磁铁矿", lexed.slots.requested_topics)
        self.assertIn("硅铁比", lexed.slots.requested_topics)

    def test_empty_or_whitespace_dialog_raises_lexer_error(self) -> None:
        with self.assertRaises(DialogLexerError):
            self.lexer.lex_dialog("   \n\t  ")
        with self.assertRaises(DialogLexerError):
            self.lexer.lex_dialog([])

    def test_malformed_turn_item_raises_lexer_error(self) -> None:
        with self.assertRaises(DialogLexerError):
            self.lexer.lex_dialog([{"speaker": "foreman", "text": 12345}])  # type: ignore[list-item]
        with self.assertRaises(DialogLexerError):
            self.lexer.lex_dialog([123])  # type: ignore[list-item]

    def test_normalized_terms_exclude_punctuation_and_preserve_order(self) -> None:
        lexed = self.lexer.lex_dialog("1#闪速炉：冰铜品位65.0%、氧料比188。")
        terms = lexed.normalized_terms()
        self.assertIn("闪速炉", terms)
        self.assertIn("冰铜品位", terms)
        self.assertIn("65.0%", terms)
        self.assertLess(terms.index("冰铜品位"), terms.index("氧料比"))


if __name__ == "__main__":
    unittest.main()
