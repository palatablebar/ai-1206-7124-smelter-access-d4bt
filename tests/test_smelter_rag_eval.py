"""Unit tests for M8 smelter_rag_eval."""

from __future__ import annotations

from pathlib import Path
import unittest

from smelter_furnace_rag.smelter_rag_eval import (
    EvalCaseInput,
    EvalError,
    SmelterRagEvalService,
)
from smelter_furnace_rag.smelter_wal_db import load_json_file

ROOT = Path(__file__).resolve().parents[1]


class TestSmelterRagEval(unittest.TestCase):
    """Verify Recall@k, MRR, citation faithfulness, and empty-set vs ACL-empty discrimination."""

    def setUp(self) -> None:
        self.evaluator = SmelterRagEvalService(default_k=3)

    def test_standard_cases_compute_exact_recall_and_mrr(self) -> None:
        cases = [
            EvalCaseInput(
                case_id="c1",
                relevant_doc_ids=("SOP-FS-101-R2",),
                retrieved_doc_ids=("SOP-FS-101-R2", "SOP-FS-102-R1"),
                permitted_pool_size=4,
                decision="APPROVE",
                cited_doc_ids=("SOP-FS-101-R2",),
                grounding_ratio=1.0,
            ),
            EvalCaseInput(
                case_id="c2",
                relevant_doc_ids=("SOP-FS-102-R1",),
                retrieved_doc_ids=("SOP-FS-101-R2", "SOP-FS-102-R1"),
                permitted_pool_size=4,
                decision="APPROVE",
                cited_doc_ids=("SOP-FS-102-R1",),
                grounding_ratio=0.8,
            ),
        ]
        summary = self.evaluator.evaluate(cases, k=2)
        self.assertEqual(summary.standard_cases, 2)
        self.assertAlmostEqual(summary.mean_recall_at_k or 0.0, 1.0)
        self.assertAlmostEqual(summary.mean_mrr or 0.0, 0.75)
        self.assertAlmostEqual(summary.mean_citation_faithfulness, 0.9)

    def test_distinguishes_empty_relevant_set_from_acl_empty_pool_without_zero_division(self) -> None:
        cases = load_json_file(ROOT / "sample_data" / "smelter_eval_cases.json")["cases"]
        summary = self.evaluator.evaluate(cases, k=3)
        self.assertEqual(summary.standard_cases, 2)
        self.assertEqual(summary.empty_relevant_cases, 1)
        self.assertEqual(summary.acl_empty_pool_cases, 1)
        self.assertAlmostEqual(summary.ood_refusal_accuracy or 0.0, 1.0)
        self.assertAlmostEqual(summary.acl_block_accuracy or 0.0, 1.0)
        self.assertAlmostEqual(summary.zero_leakage_rate, 1.0)

    def test_all_empty_relevant_cases_do_not_divide_by_zero(self) -> None:
        cases = [
            EvalCaseInput(
                case_id="ood1",
                relevant_doc_ids=(),
                retrieved_doc_ids=("SOP-FS-101-R2",),
                permitted_pool_size=5,
                decision="REFUSE",
                expected_decision="REFUSE",
            )
        ]
        summary = self.evaluator.evaluate(cases, k=3)
        self.assertIsNone(summary.mean_recall_at_k)
        self.assertIsNone(summary.mean_mrr)
        self.assertEqual(summary.empty_relevant_cases, 1)
        self.assertAlmostEqual(summary.ood_refusal_accuracy or 0.0, 1.0)

    def test_empty_dataset_returns_zero_counts_safely(self) -> None:
        summary = self.evaluator.evaluate([], k=3)
        self.assertEqual(summary.total_cases, 0)
        self.assertIsNone(summary.mean_recall_at_k)
        self.assertEqual(summary.mean_citation_faithfulness, 0.0)

    def test_forbidden_or_revoked_citation_penalizes_faithfulness_and_leak_rate(self) -> None:
        cases = [
            EvalCaseInput(
                case_id="leak1",
                relevant_doc_ids=("SOP-FS-101-R2",),
                retrieved_doc_ids=("SOP-FS-101-R2",),
                permitted_pool_size=3,
                decision="APPROVE",
                cited_doc_ids=("SOP-FS-101-R1",),
                grounding_ratio=1.0,
                revoked_or_blocked_doc_ids=("SOP-FS-101-R1",),
            )
        ]
        summary = self.evaluator.evaluate(cases, k=3)
        self.assertEqual(summary.mean_citation_faithfulness, 0.0)
        self.assertEqual(summary.zero_leakage_rate, 0.0)
        self.assertEqual(summary.case_outcomes[0].leaked_forbidden_cites, ("SOP-FS-101-R1",))

    def test_invalid_k_or_negative_pool_size_raises_eval_error(self) -> None:
        with self.assertRaises(EvalError):
            SmelterRagEvalService(default_k=0)
        with self.assertRaises(EvalError):
            self.evaluator.evaluate([{"case_id": "bad", "permitted_pool_size": -1}], k=3)


if __name__ == "__main__":
    unittest.main()
