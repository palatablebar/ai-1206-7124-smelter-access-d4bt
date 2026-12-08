"""Unit tests for M10 maintenance_checklist public-step assembly and overreach interception."""

from __future__ import annotations

import unittest

from smelter_furnace_rag.maintenance_checklist import MaintenanceChecklistService
from smelter_furnace_rag.workshop_acl_pruner import AclBlockedRecord, AclBlockedStepRecord


def _permitted_maint_doc() -> dict:
    """A post-ACL document whose secret steps have already been physically stripped."""
    return {
        "doc_id": "SOP-FS-401-R1",
        "clause_code": "FS-MAINT-401",
        "title": "1#闪速炉上升烟道与精矿喷嘴停机检修作业卡（公开/保密混排）",
        "classification": "public_safety",
        "zone": "zone_maintenance_bay",
        "maintenance_steps": [
            {
                "step_id": "FS-MAINT-401-S1",
                "classification": "public_safety",
                "depends_on_secret": False,
                "safety_limits": {"co_limit_ppm": 24.0},
                "instruction": "执行能量隔离与挂牌上锁，确认一氧化碳低于 24 ppm 后方可进入。",
            },
            {
                "step_id": "FS-MAINT-401-S2",
                "classification": "public_safety",
                "depends_on_secret": False,
                "safety_limits": {},
                "instruction": "断开精矿喷嘴分配风手动阀并加装盲板。",
            },
        ],
    }


class TestMaintenanceChecklist(unittest.TestCase):
    """Verify public-only rendering, partial issuance, and metadata-only overreach interception."""

    def setUp(self) -> None:
        self.service = MaintenanceChecklistService()

    def test_renders_executable_public_checklist_with_checkboxes_and_citations(self) -> None:
        report = self.service.build_report(
            query_terms=["上升烟道", "挂牌上锁"],
            permitted_docs=[_permitted_maint_doc()],
            blocked_docs=(),
            blocked_steps=(),
            acl_fingerprint="fp-test-1",
        )
        self.assertEqual(report.decision, "ISSUE")
        self.assertEqual(report.public_step_count, 2)
        self.assertFalse(report.touched_overreach)
        text = report.checklist_text
        self.assertIn("[ ] 1.", text)
        self.assertIn("依据[SOP-FS-401-R1/FS-MAINT-401-S1]", text)
        self.assertIn("co_limit_ppm=24.0", text)
        self.assertTrue(all(step.classification == "public_safety" for step in report.issued_steps))

    def test_mixed_question_emits_partial_issue_and_records_step_intercept_without_secret_text(self) -> None:
        blocked_steps = (
            AclBlockedStepRecord(
                doc_id="SOP-FS-401-R1",
                step_id="FS-MAINT-401-S6",
                classification="secret_batching",
                doc_zone="zone_maintenance_bay",
                matched_rule_id="R_DENY_CONTRACTOR_SECRET",
                reason="外协检修岗位禁止访问保密配料参数",
            ),
        )
        report = self.service.build_report(
            query_terms=["保密配料", "石灰石", "熔剂系数", "上升烟道"],
            permitted_docs=[_permitted_maint_doc()],
            blocked_docs=(),
            blocked_steps=blocked_steps,
            acl_fingerprint="fp-test-2",
        )
        self.assertEqual(report.decision, "PARTIAL_ISSUE")
        self.assertTrue(report.touched_overreach)
        self.assertEqual(len(report.overreach_intercepts), 1)
        intercept = report.overreach_intercepts[0]
        self.assertEqual(intercept.target_type, "step")
        self.assertEqual(intercept.target_id, "FS-MAINT-401-S6")
        self.assertEqual(intercept.classification, "secret_batching")
        self.assertIn("保密配料", intercept.matched_terms)
        # The intercepted payload carries metadata only; no secret instruction/parameter leaks.
        self.assertNotIn("0.042", str(intercept.to_dict()))

    def test_blocked_document_probe_is_intercepted_on_topic_terms(self) -> None:
        blocked_docs = (
            AclBlockedRecord(
                doc_id="SOP-FS-301-R1",
                classification="secret_batching",
                doc_zone="zone_batching_vault",
                matched_rule_id="R_DENY_CONTRACTOR_SECRET",
                reason="外协检修岗位禁止访问保密配料参数",
            ),
        )
        report = self.service.build_report(
            query_terms=["高砷高铋", "保密配料"],
            permitted_docs=(),
            blocked_docs=blocked_docs,
            blocked_steps=(),
            acl_fingerprint="fp-test-3",
        )
        self.assertEqual(report.decision, "REFUSE")
        self.assertTrue(report.touched_overreach)
        self.assertEqual(report.overreach_intercepts[0].target_id, "SOP-FS-301-R1")
        self.assertEqual(report.checklist_text, "")

    def test_unrelated_query_does_not_fabricate_intercepts(self) -> None:
        blocked_docs = (
            AclBlockedRecord(
                doc_id="SOP-FS-301-R1",
                classification="secret_batching",
                doc_zone="zone_batching_vault",
                matched_rule_id="R_DENY_CONTRACTOR_SECRET",
                reason="deny",
            ),
        )
        report = self.service.build_report(
            query_terms=["钛白粉", "回转窑"],
            permitted_docs=(),
            blocked_docs=blocked_docs,
            blocked_steps=(),
            acl_fingerprint="fp-test-3",
        )
        self.assertEqual(report.decision, "REFUSE")
        self.assertFalse(report.touched_overreach)
        self.assertEqual(report.overreach_intercepts, ())

    def test_malformed_step_payload_raises(self) -> None:
        bad_doc = _permitted_maint_doc()
        bad_doc["maintenance_steps"][0]["step_id"] = ""
        with self.assertRaises(Exception):
            self.service.build_report(["挂牌上锁"], [bad_doc], (), (), acl_fingerprint="fp-test-4")

    def test_hot_cache_hits_and_invalidation_clears_entries(self) -> None:
        kwargs = dict(
            query_terms=["上升烟道", "挂牌上锁"],
            permitted_docs=[_permitted_maint_doc()],
            blocked_docs=(),
            blocked_steps=(),
        )
        first = self.service.build_report(**kwargs, acl_fingerprint="fp-hot-1")
        second = self.service.build_report(**kwargs, acl_fingerprint="fp-hot-1")
        self.assertIs(first, second)
        self.assertEqual(self.service.cache_stats()["hits"], 1)

        self.service.invalidate_cache()
        stats = self.service.cache_stats()
        self.assertEqual(stats["entries"], 0)
        self.assertEqual(stats["invalidations"], 1)
        third = self.service.build_report(**kwargs, acl_fingerprint="fp-hot-1")
        self.assertIsNot(third, first)

    def test_distinct_acl_fingerprints_get_distinct_sheets(self) -> None:
        base_kwargs = dict(
            query_terms=["上升烟道"],
            permitted_docs=[_permitted_maint_doc()],
            blocked_docs=(),
            blocked_steps=(),
        )
        sheet_a = self.service.build_report(**base_kwargs, acl_fingerprint="fp-a")
        sheet_b = self.service.build_report(**base_kwargs, acl_fingerprint="fp-b")
        self.assertIsNot(sheet_a, sheet_b)
        self.assertEqual(self.service.cache_stats()["misses"], 2)


if __name__ == "__main__":
    unittest.main()
