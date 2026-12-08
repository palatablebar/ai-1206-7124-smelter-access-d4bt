"""Unit tests for M9 clearance_grant_vault scoping, persistence, and cross-instance hot reload."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from smelter_furnace_rag.clearance_grant_vault import (
    ClearanceGrantError,
    ClearanceGrantVaultService,
)
from smelter_furnace_rag.smelter_wal_db import SmelterWalDatabase

KNOWN_CLASSIFICATIONS = {
    "public_safety",
    "prep_routine",
    "furnace_control",
    "secret_batching",
}


class TestClearanceGrantVault(unittest.TestCase):
    """Verify strict scope triples, optimistic persistence, revocation, and hot reload."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db = SmelterWalDatabase(Path(self.tmp_dir.name) / "clearance_test.sqlite3")
        self.vault = ClearanceGrantVaultService(self.db)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _grant(self, operator: str = "ext_welder_01", classification: str = "furnace_control"):
        return self.vault.grant(
            operator_id=operator,
            user_role="external_contractor",
            workshop_zone="zone_maintenance_bay",
            classification=classification,
            granted_by="workshop_director",
            reason="limited maintenance window",
            known_classifications=KNOWN_CLASSIFICATIONS,
        )

    def test_empty_state_starts_at_version_zero(self) -> None:
        state = self.vault.state()
        self.assertEqual(state.head_version, 0)
        self.assertEqual(state.active_grants, ())
        self.assertEqual(self.vault.resolve_overrides("ext_welder_01", "zone_maintenance_bay", tuple(KNOWN_CLASSIFICATIONS)), ())

    def test_grant_persists_and_resolves_only_for_exact_scope_triple(self) -> None:
        receipt = self._grant()
        self.assertEqual(receipt.action, "GRANT")
        self.assertEqual(receipt.clearance_version, 1)
        self.assertEqual(len(receipt.clearance_hash), 64)

        overrides = self.vault.resolve_overrides(
            "ext_welder_01", "zone_maintenance_bay", tuple(KNOWN_CLASSIFICATIONS)
        )
        self.assertEqual(overrides, ("furnace_control",))
        # Different operator or zone must never inherit the grant.
        self.assertEqual(
            self.vault.resolve_overrides("ext_welder_99", "zone_maintenance_bay", tuple(KNOWN_CLASSIFICATIONS)),
            (),
        )
        self.assertEqual(
            self.vault.resolve_overrides("ext_welder_01", "zone_common_corridor", tuple(KNOWN_CLASSIFICATIONS)),
            (),
        )

    def test_duplicate_active_scope_is_rejected_but_regrant_after_revoke_works(self) -> None:
        self._grant()
        with self.assertRaises(ClearanceGrantError):
            self._grant()
        self.vault.revoke(
            operator_id="ext_welder_01",
            workshop_zone="zone_maintenance_bay",
            classification="furnace_control",
            revoked_by="workshop_director",
            reason="window closed",
        )
        regrant = self._grant()
        self.assertEqual(regrant.clearance_version, 3)
        grants = self.vault.list_grants()
        self.assertEqual(len(grants), 2)
        revoked_rows = [g for g in grants if g.revoked_at is not None]
        active_rows = [g for g in grants if g.active]
        self.assertEqual(len(revoked_rows), 1)
        self.assertEqual(len(active_rows), 1)
        self.assertEqual(active_rows[0].grant_id, regrant.grant_id)

    def test_revoke_missing_scope_and_unknown_classification_raise(self) -> None:
        with self.assertRaises(ClearanceGrantError):
            self.vault.revoke(
                operator_id="ghost",
                workshop_zone="zone_maintenance_bay",
                classification="furnace_control",
                revoked_by="workshop_director",
                reason="none",
            )
        with self.assertRaises(ClearanceGrantError):
            self.vault.grant(
                operator_id="ext_welder_01",
                user_role="external_contractor",
                workshop_zone="zone_maintenance_bay",
                classification="cosmic_top_secret",
                granted_by="workshop_director",
                reason="bad level",
                known_classifications=KNOWN_CLASSIFICATIONS,
            )

    def test_second_instance_hot_reloads_after_external_grant_and_revoke(self) -> None:
        instance_a = ClearanceGrantVaultService(self.db)
        instance_b = ClearanceGrantVaultService(self.db)
        self.assertEqual(instance_b.head_version, 0)

        instance_a.grant(
            operator_id="ext_welder_01",
            user_role="external_contractor",
            workshop_zone="zone_maintenance_bay",
            classification="secret_batching",
            granted_by="director",
            reason="vault access",
            known_classifications=KNOWN_CLASSIFICATIONS,
        )
        # B performs a cheap head check and picks up A's committed grant on its next interaction.
        synced = instance_b.sync()
        self.assertEqual(synced.head_version, 1)
        self.assertEqual(
            instance_b.resolve_overrides("ext_welder_01", "zone_maintenance_bay", tuple(KNOWN_CLASSIFICATIONS)),
            ("secret_batching",),
        )

        instance_a.revoke(
            operator_id="ext_welder_01",
            workshop_zone="zone_maintenance_bay",
            classification="secret_batching",
            revoked_by="director",
            reason="window closed",
        )
        instance_b.sync()
        self.assertEqual(
            instance_b.resolve_overrides("ext_welder_01", "zone_maintenance_bay", tuple(KNOWN_CLASSIFICATIONS)),
            (),
        )
        self.assertEqual(instance_b.head_version, 2)

    def test_listener_fires_on_every_head_advance(self) -> None:
        seen_versions: list[int] = []
        self.vault.register_listener(lambda state: seen_versions.append(state.head_version))
        self._grant()
        self.vault.revoke(
            operator_id="ext_welder_01",
            workshop_zone="zone_maintenance_bay",
            classification="furnace_control",
            revoked_by="workshop_director",
            reason="window closed",
        )
        self.assertEqual(seen_versions, [1, 2])

    def test_export_includes_full_history_and_head_metadata(self) -> None:
        self._grant()
        export = self.vault.export_grants_json()
        self.assertEqual(export["head_version"], 1)
        self.assertEqual(len(export["grants"]), 1)
        self.assertEqual(export["grants"][0]["operator_id"], "ext_welder_01")


if __name__ == "__main__":
    unittest.main()
