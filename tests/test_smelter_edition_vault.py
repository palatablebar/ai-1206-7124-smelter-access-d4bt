"""Unit tests for M6 smelter_edition_vault."""

from __future__ import annotations

import copy
from pathlib import Path
import tempfile
import unittest

from smelter_furnace_rag.charge_cite_ledger import ChargeCiteLedgerService
from smelter_furnace_rag.flash_rev_resolver import FlashRevResolverService
from smelter_furnace_rag.smelter_edition_vault import (
    EditionValidationError,
    SmelterEditionVaultService,
    StaleEditionVersionError,
)
from smelter_furnace_rag.smelter_wal_db import SmelterWalDatabase, load_json_file
from smelter_furnace_rag.workshop_acl_pruner import (
    WorkshopAccessContext,
    WorkshopAclPrunerService,
)

ROOT = Path(__file__).resolve().parents[1]


class TestSmelterEditionVault(unittest.TestCase):
    """Verify SQLite WAL BEGIN IMMEDIATE optimistic locking and 3-downstream cache invalidation."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db = SmelterWalDatabase(Path(self.tmp_dir.name) / "vault_test.sqlite3")
        self.policy = load_json_file(ROOT / "configs" / "smelter_rag_policy.json")
        self.corpus = load_json_file(ROOT / "configs" / "flash_sop_seed.json")
        self.init_hash = SmelterEditionVaultService.bundle_hash(self.policy, self.corpus)

        self.acl = WorkshopAclPrunerService(self.policy["acl"], self.init_hash)
        self.rev = FlashRevResolverService(self.init_hash)
        self.ledger = ChargeCiteLedgerService(self.db, self.init_hash)
        self.vault = SmelterEditionVaultService(
            db=self.db,
            initial_policy=self.policy,
            initial_corpus=self.corpus,
            acl_pruner=self.acl,
            rev_resolver=self.rev,
            cite_ledger=self.ledger,
        )

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_bootstrap_initializes_wal_mode_and_version_one(self) -> None:
        state = self.vault.get_state()
        self.assertEqual(state.active_version, 1)
        self.assertEqual(state.wal_mode, "wal")
        self.assertEqual(state.config_hash, self.init_hash)
        self.assertEqual(len(state.history), 1)

    def test_stale_expected_version_rejected_without_mutating_state(self) -> None:
        new_policy = copy.deepcopy(self.policy)
        new_policy["version_tag"] = "2026.12.02-r1"
        receipt = self.vault.publish_edition(expected_version=1, new_policy=new_policy, actor="chief_a")
        self.assertEqual(receipt.new_version, 2)

        stale_policy = copy.deepcopy(self.policy)
        stale_policy["version_tag"] = "stale-overwrite"
        with self.assertRaises(StaleEditionVersionError) as ctx:
            self.vault.publish_edition(expected_version=1, new_policy=stale_policy, actor="stale_actor")
        self.assertEqual(ctx.exception.expected_version, 1)
        self.assertEqual(ctx.exception.actual_version, 2)

        state = self.vault.get_state()
        self.assertEqual(state.active_version, 2)
        self.assertEqual(state.policy["version_tag"], "2026.12.02-r1")

    def test_publish_broadcasts_invalidation_to_three_downstream_modules(self) -> None:
        # Warm caches in all three downstream modules.
        self.acl.prune(
            WorkshopAccessContext("smelter_control", "zone_flash_furnace"),
            self.corpus["documents"],
        )
        self.rev.resolve(self.corpus["documents"], query_utc="2026-12-06T08:00:00Z")
        self.ledger.summarize_cached()

        self.assertEqual(self.acl.cache_stats()["entries"], 1)
        self.assertEqual(self.rev.cache_stats()["entries"], 1)
        self.assertEqual(self.ledger.cache_stats()["entries"], 1)

        updated_policy = copy.deepcopy(self.policy)
        updated_policy["version_tag"] = "2026.12.03-r1"
        receipt = self.vault.publish_edition(
            expected_version=1,
            new_policy=updated_policy,
            actor="chief_metallurgist",
            reason="Update policy version tag",
        )

        self.assertEqual(
            set(receipt.invalidated_modules),
            {"workshop_acl_pruner", "flash_rev_resolver", "charge_cite_ledger"},
        )
        self.assertEqual(self.acl.cache_stats()["entries"], 0)
        self.assertEqual(self.rev.cache_stats()["entries"], 0)
        self.assertEqual(self.ledger.cache_stats()["entries"], 0)
        self.assertEqual(self.acl.config_hash, receipt.new_config_hash)
        self.assertEqual(self.rev.config_hash, receipt.new_config_hash)
        self.assertEqual(self.ledger.config_hash, receipt.new_config_hash)

    def test_revoke_revision_marks_doc_revoked_and_updates_config_hash(self) -> None:
        receipt = self.vault.revoke_revision(
            expected_version=1,
            doc_id="SOP-FS-102-R1",
            actor="chief_metallurgist",
            reason="Slag cleaning procedure temporarily suspended",
        )
        self.assertEqual(receipt.action, "REVOKE")
        self.assertEqual(receipt.new_version, 2)
        self.assertNotEqual(receipt.new_config_hash, receipt.previous_config_hash)

        state = self.vault.get_state()
        target = next(d for d in state.corpus["documents"] if d["doc_id"] == "SOP-FS-102-R1")
        self.assertEqual(target["status"], "revoked")

    def test_publish_rejects_cyclic_revision_corpus_before_commit(self) -> None:
        cyclic_corpus = copy.deepcopy(self.corpus)
        cyclic_corpus["documents"].append(
            {
                "doc_id": "SOP-CYC-1",
                "revision_id": "rev-c1",
                "supersedes": ["rev-c2"],
                "status": "active",
                "effective_start": "2026-01-01T00:00:00Z",
                "effective_end": None,
                "content": "cyc1",
            }
        )
        cyclic_corpus["documents"].append(
            {
                "doc_id": "SOP-CYC-2",
                "revision_id": "rev-c2",
                "supersedes": ["rev-c1"],
                "status": "active",
                "effective_start": "2026-01-01T00:00:00Z",
                "effective_end": None,
                "content": "cyc2",
            }
        )
        with self.assertRaises(EditionValidationError):
            self.vault.publish_edition(expected_version=1, new_corpus=cyclic_corpus)
        self.assertEqual(self.vault.get_state().active_version, 1)

    def test_revoke_unknown_doc_raises_validation_error(self) -> None:
        with self.assertRaises(EditionValidationError):
            self.vault.revoke_revision(expected_version=1, doc_id="SOP-DOES-NOT-EXIST")


if __name__ == "__main__":
    unittest.main()
