"""Unit tests for M7 charge_cite_ledger."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from smelter_furnace_rag.charge_cite_ledger import (
    ChargeCiteLedgerService,
    LedgerError,
)
from smelter_furnace_rag.smelter_wal_db import SmelterWalDatabase


class TestChargeCiteLedger(unittest.TestCase):
    """Verify SHA-256 hash chain linking, tamper detection, cache invalidation, and atomic export."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db = SmelterWalDatabase(Path(self.tmp_dir.name) / "ledger_test.sqlite3")
        self.ledger = ChargeCiteLedgerService(self.db, config_hash="hash_v1")

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_empty_ledger_verifies_genesis_anchor(self) -> None:
        res = self.ledger.verify_chain()
        self.assertTrue(res.valid)
        self.assertEqual(res.total_entries, 0)

    def test_multi_entry_hash_chain_links_sequentially_and_verifies(self) -> None:
        e1 = self.ledger.record_event(
            event_type="CHECKLIST_ISSUED",
            user_role="smelter_control",
            workshop_zone="zone_flash_furnace",
            decision="APPROVE",
            payload={"cited_doc_ids": ["SOP-FS-101-R2"]},
        )
        e2 = self.ledger.record_event(
            event_type="ACL_BLOCKED",
            user_role="external_contractor",
            workshop_zone="zone_maintenance_bay",
            decision="REFUSE",
            payload={"blocked_acl_doc_ids": ["SOP-FS-301-R1"]},
        )
        self.assertEqual(e2.prev_hash, e1.entry_hash)
        ver = self.ledger.verify_chain()
        self.assertTrue(ver.valid)
        self.assertEqual(ver.total_entries, 2)
        self.assertEqual(ver.head_hash, e2.entry_hash)

    def test_tampering_payload_in_sqlite_breaks_sha256_chain_verification(self) -> None:
        e1 = self.ledger.record_event(
            event_type="CHECKLIST_ISSUED",
            user_role="smelter_control",
            workshop_zone="zone_flash_furnace",
            decision="APPROVE",
            payload={"cited_doc_ids": ["SOP-FS-101-R2"]},
        )
        conn = self.db.connect()
        try:
            conn.execute(
                "UPDATE cite_ledger_entries SET payload_json = ? WHERE seq_id = ?;",
                ('{"cited_doc_ids":["TAMPERED"]}', e1.seq_id),
            )
        finally:
            conn.close()

        ver = self.ledger.verify_chain()
        self.assertFalse(ver.valid)
        self.assertEqual(ver.broken_at_seq, e1.seq_id)

    def test_config_hash_summary_cache_hits_and_invalidates(self) -> None:
        self.ledger.record_event(
            event_type="REFUSAL_ISSUED",
            user_role="smelter_control",
            workshop_zone="zone_flash_furnace",
            decision="REFUSE",
            payload={"reason": "low evidence"},
        )
        first = self.ledger.summarize_cached()
        second = self.ledger.summarize_cached()
        self.assertFalse(first["cache_hit"])
        self.assertTrue(second["cache_hit"])

        self.ledger.invalidate_cache("hash_v2")
        stats = self.ledger.cache_stats()
        self.assertEqual(stats["entries"], 0)
        self.assertEqual(stats["invalidations"], 1)
        self.assertEqual(stats["config_hash"], "hash_v2")

    def test_atomic_json_export_writes_valid_snapshot_without_leftover_tmp(self) -> None:
        self.ledger.record_event(
            event_type="CHECKLIST_ISSUED",
            user_role="chief_metallurgist",
            workshop_zone="zone_batching_vault",
            decision="APPROVE",
            payload={"cited_doc_ids": ["SOP-FS-301-R1"]},
        )
        export_path = Path(self.tmp_dir.name) / "exports" / "ledger_snapshot.json"
        written = self.ledger.export_atomic_json(export_path)
        self.assertTrue(written.is_file())
        data = json.loads(written.read_text(encoding="utf-8"))
        self.assertTrue(data["verification"]["valid"])
        self.assertEqual(len(data["entries"]), 1)
        tmp_leftovers = [p for p in written.parent.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(tmp_leftovers, [])

    def test_empty_event_type_or_corrupted_export_raises_ledger_error(self) -> None:
        with self.assertRaises(LedgerError):
            self.ledger.record_event("", "smelter_control", "zone_flash_furnace", "APPROVE", {})

        entry = self.ledger.record_event("CHECKLIST_ISSUED", "smelter_control", "zone_flash_furnace", "APPROVE", {})
        conn = self.db.connect()
        try:
            conn.execute("UPDATE cite_ledger_entries SET prev_hash = 'BROKEN' WHERE seq_id = ?;", (entry.seq_id,))
        finally:
            conn.close()

        with self.assertRaises(LedgerError):
            self.ledger.export_atomic_json(Path(self.tmp_dir.name) / "bad_export.json")


if __name__ == "__main__":
    unittest.main()
