"""Unit tests for M2 workshop_acl_pruner."""

from __future__ import annotations

import copy
from pathlib import Path
import unittest

from smelter_furnace_rag.smelter_wal_db import compute_config_hash, load_json_file
from smelter_furnace_rag.workshop_acl_pruner import (
    AclPolicyError,
    WorkshopAccessContext,
    WorkshopAclPrunerService,
)

ROOT = Path(__file__).resolve().parents[1]


class TestWorkshopAclPruner(unittest.TestCase):
    """Verify pre-retrieval workshop ACL filtering, priority order independence, and cache binding."""

    def setUp(self) -> None:
        self.policy = load_json_file(ROOT / "configs" / "smelter_rag_policy.json")
        self.corpus = load_json_file(ROOT / "configs" / "flash_sop_seed.json")
        self.config_hash = compute_config_hash(self.policy)
        self.pruner = WorkshopAclPrunerService(self.policy["acl"], self.config_hash)

    def test_external_contractor_prunes_secret_and_control_docs(self) -> None:
        ctx = WorkshopAccessContext(user_role="external_contractor", workshop_zone="zone_maintenance_bay")
        res = self.pruner.prune(ctx, self.corpus["documents"])
        permitted_ids = {d["doc_id"] for d in res.permitted_docs}
        blocked_ids = {b.doc_id for b in res.blocked_records}

        # SOP-FS-401-R1 is a public_safety maintenance card; the contractor keeps the document
        # but its confidential maintenance steps are physically stripped before retrieval.
        self.assertEqual(permitted_ids, {"SOP-FS-001-R1", "SOP-FS-401-R1"})
        self.assertIn("SOP-FS-301-R1", blocked_ids)
        self.assertIn("SOP-FS-101-R2", blocked_ids)

        maint_doc = next(d for d in res.permitted_docs if d["doc_id"] == "SOP-FS-401-R1")
        kept_step_ids = {s["step_id"] for s in maint_doc["maintenance_steps"]}
        self.assertEqual(
            kept_step_ids,
            {"FS-MAINT-401-S1", "FS-MAINT-401-S2", "FS-MAINT-401-S3"},
        )
        blocked_step_map = {rec.step_id: rec for rec in res.blocked_steps}
        self.assertEqual(
            set(blocked_step_map),
            {"FS-MAINT-401-S4", "FS-MAINT-401-S5", "FS-MAINT-401-S6"},
        )
        self.assertEqual(blocked_step_map["FS-MAINT-401-S6"].matched_rule_id, "R_DENY_CONTRACTOR_SECRET")
        # Secret step instruction text must never survive into the permitted document payload.
        sanitized = str(maint_doc)
        self.assertNotIn("0.042", sanitized)
        self.assertNotIn("掺配上限", sanitized)

    def test_trusted_clearance_override_unlocks_scoped_classification(self) -> None:
        ctx = WorkshopAccessContext(
            user_role="external_contractor",
            workshop_zone="zone_maintenance_bay",
            operator_id="ext_welder_01",
            trusted_clearance_overrides=("furnace_control",),
        )
        res = self.pruner.prune(ctx, self.corpus["documents"])
        maint_doc = next(d for d in res.permitted_docs if d["doc_id"] == "SOP-FS-401-R1")
        kept_step_ids = {s["step_id"] for s in maint_doc["maintenance_steps"]}
        # The grant releases only furnace_control; secret_batching remains isolated.
        self.assertIn("FS-MAINT-401-S5", kept_step_ids)
        self.assertNotIn("FS-MAINT-401-S6", kept_step_ids)
        self.assertEqual(res.applied_clearance_overrides, ("furnace_control",))
        blocked_step_map = {rec.step_id: rec for rec in res.blocked_steps}
        self.assertNotIn("FS-MAINT-401-S5", blocked_step_map)
        self.assertIn("FS-MAINT-401-S6", blocked_step_map)

    def test_request_supplied_clearance_overrides_are_rejected(self) -> None:
        # Direct client-side overrides must never be honored; only the vault may inject trusted ones.
        ctx = WorkshopAccessContext(
            user_role="external_contractor",
            workshop_zone="zone_maintenance_bay",
            clearance_overrides=("secret_batching",),
        )
        with self.assertRaises(AclPolicyError):
            self.pruner.prune(ctx, self.corpus["documents"])

    def test_step_level_cache_is_keyed_by_trusted_overrides(self) -> None:
        plain_ctx = WorkshopAccessContext(
            user_role="external_contractor",
            workshop_zone="zone_maintenance_bay",
            operator_id="ext_welder_01",
        )
        granted_ctx = WorkshopAccessContext(
            user_role="external_contractor",
            workshop_zone="zone_maintenance_bay",
            operator_id="ext_welder_01",
            trusted_clearance_overrides=("furnace_control",),
        )
        first = self.pruner.prune(plain_ctx, self.corpus["documents"])
        second = self.pruner.prune(plain_ctx, self.corpus["documents"])
        granted = self.pruner.prune(granted_ctx, self.corpus["documents"])
        self.assertTrue(second.cache_hit)
        self.assertFalse(granted.cache_hit)
        plain_doc = next(d for d in first.permitted_docs if d["doc_id"] == "SOP-FS-401-R1")
        granted_doc = next(d for d in granted.permitted_docs if d["doc_id"] == "SOP-FS-401-R1")
        self.assertEqual(len(plain_doc["maintenance_steps"]), 3)
        self.assertEqual(len(granted_doc["maintenance_steps"]), 4)

    def test_smelter_control_can_read_furnace_control_but_not_secret_batching(self) -> None:
        ctx = WorkshopAccessContext(user_role="smelter_control", workshop_zone="zone_flash_furnace")
        res = self.pruner.prune(ctx, self.corpus["documents"])
        permitted_ids = {d["doc_id"] for d in res.permitted_docs}
        blocked_map = {b.doc_id: b for b in res.blocked_records}

        self.assertIn("SOP-FS-101-R2", permitted_ids)
        self.assertIn("SOP-FS-103-R2", permitted_ids)
        self.assertNotIn("SOP-FS-301-R1", permitted_ids)
        self.assertEqual(blocked_map["SOP-FS-301-R1"].matched_rule_id, "R_DENY_CONTROL_SECRET_BATCH")

    def test_rule_arbitration_is_order_independent_across_shuffled_rules(self) -> None:
        reversed_policy = copy.deepcopy(self.policy["acl"])
        reversed_policy["rules"] = list(reversed(reversed_policy["rules"]))
        pruner_rev = WorkshopAclPrunerService(reversed_policy, self.config_hash)

        for role, zone in (
            ("external_contractor", "zone_maintenance_bay"),
            ("prep_patrol", "zone_dryer_feed"),
            ("smelter_control", "zone_flash_furnace"),
            ("chief_metallurgist", "zone_batching_vault"),
        ):
            ctx = WorkshopAccessContext(user_role=role, workshop_zone=zone)
            r1 = self.pruner.prune(ctx, self.corpus["documents"])
            r2 = pruner_rev.prune(ctx, self.corpus["documents"])
            self.assertEqual(
                [d["doc_id"] for d in r1.permitted_docs],
                [d["doc_id"] for d in r2.permitted_docs],
            )
            self.assertEqual(
                [b.matched_rule_id for b in r1.blocked_records],
                [b.matched_rule_id for b in r2.blocked_records],
            )

    def test_equal_priority_deny_overrides_allow_regardless_of_order(self) -> None:
        acl_cfg = copy.deepcopy(self.policy["acl"])
        acl_cfg["rules"] = [
            {
                "rule_id": "R_ALLOW_TIE",
                "priority": 120,
                "effect": "allow",
                "roles": ["smelter_control"],
                "classifications": ["secret_batching"],
                "zones": ["*"],
                "reason": "tie allow",
            },
            {
                "rule_id": "R_DENY_TIE",
                "priority": 120,
                "effect": "deny",
                "roles": ["smelter_control"],
                "classifications": ["secret_batching"],
                "zones": ["*"],
                "reason": "tie deny wins",
            },
        ]
        pruner = WorkshopAclPrunerService(acl_cfg, "hash_tie")
        ctx = WorkshopAccessContext(user_role="smelter_control", workshop_zone="zone_flash_furnace")
        res = pruner.prune(ctx, self.corpus["documents"])
        blocked_ids = {b.doc_id: b.matched_rule_id for b in res.blocked_records}
        self.assertEqual(blocked_ids["SOP-FS-301-R1"], "R_DENY_TIE")

    def test_config_hash_cache_hits_and_invalidation_clears_entries(self) -> None:
        ctx = WorkshopAccessContext(user_role="smelter_control", workshop_zone="zone_flash_furnace")
        first = self.pruner.prune(ctx, self.corpus["documents"])
        second = self.pruner.prune(ctx, self.corpus["documents"])
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)

        self.pruner.invalidate_cache(new_config_hash="new_hash_v2")
        stats = self.pruner.cache_stats()
        self.assertEqual(stats["entries"], 0)
        self.assertEqual(stats["invalidations"], 1)
        self.assertEqual(stats["config_hash"], "new_hash_v2")

        third = self.pruner.prune(ctx, self.corpus["documents"])
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.config_hash, "new_hash_v2")

    def test_invalid_role_or_empty_zone_raises_or_blocks(self) -> None:
        with self.assertRaises(AclPolicyError):
            self.pruner.prune(
                WorkshopAccessContext(user_role="", workshop_zone="zone_flash_furnace"),
                self.corpus["documents"],
            )
        res = self.pruner.prune(
            WorkshopAccessContext(user_role="unknown_visitor", workshop_zone="zone_flash_furnace"),
            self.corpus["documents"],
        )
        self.assertEqual(len(res.permitted_docs), 0)
        self.assertEqual(len(res.blocked_records), len(self.corpus["documents"]))


if __name__ == "__main__":
    unittest.main()
