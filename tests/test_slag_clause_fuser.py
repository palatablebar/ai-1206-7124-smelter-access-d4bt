"""Unit tests for M4 slag_clause_fuser."""

from __future__ import annotations

from pathlib import Path
import unittest

from smelter_furnace_rag.slag_clause_fuser import (
    BatchQueryItem,
    FusionError,
    SlagClauseFuserService,
)
from smelter_furnace_rag.smelter_wal_db import load_json_file

ROOT = Path(__file__).resolve().parents[1]


class TestSlagClauseFuser(unittest.TestCase):
    """Verify BM25 + process-vector cosine RRF fusion, scaling invariance, and batch invariance."""

    def setUp(self) -> None:
        self.fuser = SlagClauseFuserService(bm25_k1=1.5, bm25_b=0.75, rrf_k=60)
        seed = load_json_file(ROOT / "configs" / "flash_sop_seed.json")["documents"]
        self.active_docs = [d for d in seed if d.get("status") == "active"]

    def test_rrf_ranking_is_strictly_invariant_to_positive_constant_path_scaling(self) -> None:
        terms = ["1#闪速炉", "冰铜品位", "氧料比", "65.0%", "188"]
        slots = {"furnace_unit": "1#闪速炉", "matte_grade_pct": 65.0, "oxygen_conc_ratio": 188.0}

        base = self.fuser.fuse(terms, self.active_docs, query_slots=slots, top_k=5)
        bm25_1000x = self.fuser.fuse(terms, self.active_docs, query_slots=slots, top_k=5, bm25_scale=1000.0)
        vec_1000x = self.fuser.fuse(terms, self.active_docs, query_slots=slots, top_k=5, vector_scale=1000.0)
        both_scaled = self.fuser.fuse(
            terms, self.active_docs, query_slots=slots, top_k=5, bm25_scale=0.005, vector_scale=500.0
        )

        self.assertEqual([h.doc_id for h in base.hits], [h.doc_id for h in bm25_1000x.hits])
        self.assertEqual([h.doc_id for h in base.hits], [h.doc_id for h in vec_1000x.hits])
        self.assertEqual([h.doc_id for h in base.hits], [h.doc_id for h in both_scaled.hits])
        self.assertEqual(base.raw_rrf_scores, bm25_1000x.raw_rrf_scores)
        self.assertEqual(base.raw_rrf_scores, vec_1000x.raw_rrf_scores)
        self.assertEqual(base.raw_rrf_scores, both_scaled.raw_rrf_scores)

    def test_batch_invariance_between_single_query_and_mixed_length_padded_batch(self) -> None:
        q1_terms = ["冰铜品位", "氧料比", "硅铁比"]
        q2_terms = ["蒸汽干燥机", "含水率"]
        q1_slots = {"furnace_unit": "1#闪速炉", "matte_grade_pct": 65.0}

        single_1 = self.fuser.fuse(q1_terms, self.active_docs, query_slots=q1_slots, top_k=5, query_id="q1")
        single_2 = self.fuser.fuse(q2_terms, self.active_docs, top_k=5, query_id="q2")

        batch = [
            BatchQueryItem(
                query_id="q1",
                terms=tuple(q1_terms) + ("__PAD__",) * 9,
                valid_mask=(True, True, True) + (False,) * 9,
                slots=q1_slots,
            ),
            BatchQueryItem(
                query_id="q2",
                terms=tuple(q2_terms) + ("__PAD__",) * 10,
                valid_mask=(True, True) + (False,) * 10,
            ),
        ]
        batched = self.fuser.fuse_batch(batch, self.active_docs, top_k=5)

        self.assertEqual([h.doc_id for h in batched[0].hits], [h.doc_id for h in single_1.hits])
        self.assertEqual([h.doc_id for h in batched[1].hits], [h.doc_id for h in single_2.hits])
        for h_b, h_s in zip(batched[0].hits, single_1.hits):
            self.assertAlmostEqual(h_b.bm25_score, h_s.bm25_score, places=12)
            self.assertAlmostEqual(h_b.vector_score, h_s.vector_score, places=12)
            self.assertAlmostEqual(h_b.rrf_score, h_s.rrf_score, places=12)

    def test_furnace_unit_and_matte_query_ranks_sop_101_r2_first(self) -> None:
        res = self.fuser.fuse(
            ["1#闪速炉", "冰铜品位", "氧料比", "65.0%"],
            self.active_docs,
            query_slots={"furnace_unit": "1#闪速炉", "matte_grade_pct": 65.0, "oxygen_conc_ratio": 188.0},
            top_k=3,
        )
        self.assertEqual(res.hits[0].doc_id, "SOP-FS-101-R2")

    def test_empty_document_pool_returns_empty_hits_safely(self) -> None:
        res = self.fuser.fuse(["冰铜品位"], [], top_k=5)
        self.assertEqual(res.candidate_pool_size, 0)
        self.assertEqual(len(res.hits), 0)

    def test_mismatched_mask_length_raises_fusion_error(self) -> None:
        bad_item = BatchQueryItem(
            query_id="bad",
            terms=("冰铜品位", "__PAD__"),
            valid_mask=(True,),
        )
        with self.assertRaises(FusionError):
            self.fuser.fuse_batch([bad_item], self.active_docs)

    def test_non_positive_scaling_or_topk_raises_fusion_error(self) -> None:
        with self.assertRaises(FusionError):
            self.fuser.fuse(["冰铜品位"], self.active_docs, bm25_scale=0.0)
        with self.assertRaises(FusionError):
            self.fuser.fuse(["冰铜品位"], self.active_docs, top_k=0)

    def test_padding_tokens_without_explicit_mask_are_still_ignored(self) -> None:
        single = self.fuser.fuse(["沉淀池", "渣含铜"], self.active_docs, top_k=3)
        padded = BatchQueryItem(query_id="p1", terms=("沉淀池", "__PAD__", "渣含铜", "__PAD__"))
        batched = self.fuser.fuse_batch([padded], self.active_docs, top_k=3)
        self.assertEqual([h.doc_id for h in batched[0].hits], [h.doc_id for h in single.hits])
        self.assertAlmostEqual(batched[0].hits[0].rrf_score, single.hits[0].rrf_score, places=12)


if __name__ == "__main__":
    unittest.main()
