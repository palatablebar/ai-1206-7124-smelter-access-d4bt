"""Unit tests for M5 furnace_ground_check."""

from __future__ import annotations

from decimal import Decimal, getcontext
import math
import unittest

from smelter_furnace_rag.furnace_ground_check import (
    FurnaceGroundCheckService,
    GroundingError,
)


class TestFurnaceGroundCheck(unittest.TestCase):
    """Verify shifted Softmax stability, sentence grounding checks, and OOD/ACL refusal."""

    def setUp(self) -> None:
        self.grounder = FurnaceGroundCheckService(
            temperature=1.25,
            free_energy_threshold=-2.15,
            min_confidence=0.28,
            min_grounding_ratio=0.65,
        )
        self.sample_clauses = [
            {
                "doc_id": "SOP-FS-101-R2",
                "title": "1#闪速炉正常工况冰铜品位与氧料比基准规程（2026修订二版）",
                "content": "1#闪速炉稳定运行期间目标冰铜品位控制在 64.0% 至 66.0%（中心值 65.0%），对应工艺氧料比维持 185 至 192 Nm3/t（基准 188 Nm3/t），反应塔下部温度保持 1320°C，炉渣硅铁比 SiO2/Fe 维持 0.85。",
                "parameters": {"matte_grade_pct": 65.0, "oxygen_conc_ratio": 188.0, "slag_sio2_fe_ratio": 0.85},
                "bm25_score": 4.2,
                "vector_score": 0.82,
            },
            {
                "doc_id": "SOP-FS-102-R1",
                "title": "沉淀池渣层过厚与冰铜含铜偏高处置细则",
                "content": "当沉淀池渣含铜超过 1.15% 时，应将硅铁比 SiO2/Fe 上调至 0.88。",
                "parameters": {"slag_sio2_fe_ratio": 0.88},
                "bm25_score": 1.1,
                "vector_score": 0.25,
            },
        ]

    def test_extreme_500_logits_shifted_softmax_matches_high_precision_decimal(self) -> None:
        logits = [500.0, 498.5, 495.0]
        cal = self.grounder.calibrate_logits(logits, temperature=1.25)

        getcontext().prec = 60
        temp = Decimal("1.25")
        dec_exps = [(Decimal(str(z)) / temp).exp() for z in logits]
        dec_sum = sum(dec_exps)
        dec_probs = [float(val / dec_sum) for val in dec_exps]

        self.assertTrue(all(math.isfinite(p) for p in cal.probabilities))
        self.assertAlmostEqual(sum(cal.probabilities), 1.0, places=9)
        for p_got, p_exp in zip(cal.probabilities, dec_probs):
            self.assertLess(abs(p_got - p_exp), 1e-7)

    def test_valid_cited_checklist_is_approved(self) -> None:
        checklist = "依据 [SOP-FS-101-R2]：1#闪速炉目标冰铜品位中心值 65.0%，氧料比基准 188 Nm3/t，硅铁比维持 0.85。"
        report = self.grounder.verify_checklist(
            query_terms=["1#闪速炉", "冰铜品位", "氧料比", "硅铁比"],
            permitted_clauses=self.sample_clauses,
            candidate_checklist=checklist,
        )
        self.assertEqual(report.decision, "APPROVE")
        self.assertEqual(report.grounding_ratio, 1.0)
        self.assertEqual(report.cited_doc_ids, ("SOP-FS-101-R2",))

    def test_ungrounded_numeric_hallucination_or_revoked_cite_triggers_refusal(self) -> None:
        bad_checklist = (
            "依据 [SOP-FS-101-R1]：旧版冰铜品位 61.5%。"
            "依据 [SOP-FS-101-R2]：反应塔氧料比调至 240 Nm3/t。"
        )
        report = self.grounder.verify_checklist(
            query_terms=["冰铜品位", "氧料比"],
            permitted_clauses=self.sample_clauses,
            candidate_checklist=bad_checklist,
        )
        self.assertEqual(report.decision, "REFUSE")
        self.assertEqual(report.grounding_ratio, 0.0)
        self.assertIsNotNone(report.refusal_reason)

    def test_low_evidence_ood_query_refused_by_free_energy_threshold(self) -> None:
        ood_clauses = [
            {
                "doc_id": "SOP-FS-101-R2",
                "title": "1#闪速炉正常工况冰铜品位规程",
                "content": "1#闪速炉稳定运行期间目标冰铜品位 65.0%。",
                "parameters": {"matte_grade_pct": 65.0},
                "bm25_score": 0.0,
                "vector_score": 0.0,
            }
        ]
        report = self.grounder.verify_checklist(
            query_terms=["钛白粉", "回转窑", "煅烧带"],
            permitted_clauses=ood_clauses,
        )
        self.assertEqual(report.decision, "REFUSE")
        self.assertGreater(report.calibration.free_energy, self.grounder.free_energy_threshold)

    def test_acl_blocked_all_immediately_refuses_with_empty_checklist(self) -> None:
        report = self.grounder.verify_checklist(
            query_terms=["保密配料"],
            permitted_clauses=[],
            acl_blocked_all=True,
        )
        self.assertEqual(report.decision, "REFUSE")
        self.assertEqual(report.checklist_text, "")
        self.assertIn("越权", report.refusal_reason or "")

    def test_invalid_temperature_or_thresholds_raise_grounding_error(self) -> None:
        with self.assertRaises(GroundingError):
            FurnaceGroundCheckService(temperature=0.0)
        with self.assertRaises(GroundingError):
            FurnaceGroundCheckService(min_confidence=1.5)


if __name__ == "__main__":
    unittest.main()
