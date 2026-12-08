"""Unit tests for M3 flash_rev_resolver."""

from __future__ import annotations

from pathlib import Path
import unittest

from smelter_furnace_rag.flash_rev_resolver import (
    FlashRevResolverService,
    RevisionCycleError,
    RevisionValidationError,
)
from smelter_furnace_rag.smelter_wal_db import load_json_file

ROOT = Path(__file__).resolve().parents[1]


class TestFlashRevResolver(unittest.TestCase):
    """Verify Tarjan/DFS cycle blocking and strict UTC half-open [start, end) expiration."""

    def setUp(self) -> None:
        self.resolver = FlashRevResolverService(config_hash="hash_v1")
        self.dirty_docs = load_json_file(ROOT / "sample_data" / "flash_revisions_dirty.json")["documents"]

    def test_cycle_detection_blocks_cyclic_revisions_and_raises_in_strict_mode(self) -> None:
        with self.assertRaises(RevisionCycleError) as ctx:
            self.resolver.resolve(self.dirty_docs, query_utc="2026-06-01T00:00:00Z", raise_on_cycle=True)
        self.assertTrue(len(ctx.exception.cycles) >= 1)

        safe_res = self.resolver.resolve(self.dirty_docs, query_utc="2026-06-01T00:00:00Z", raise_on_cycle=False)
        blocked_reasons = {b.doc_id: b.reason_code for b in safe_res.blocked_revisions}
        self.assertEqual(blocked_reasons["SOP-CYC-A"], "BLOCKED_CYCLE")
        self.assertEqual(blocked_reasons["SOP-CYC-B"], "BLOCKED_CYCLE")

    def test_self_loop_revision_is_detected_and_blocked(self) -> None:
        docs = [
            {
                "doc_id": "SOP-SELF",
                "revision_id": "rev-self",
                "supersedes": ["rev-self"],
                "status": "active",
                "effective_start": "2026-01-01T00:00:00Z",
                "effective_end": None,
                "content": "self loop",
            }
        ]
        res = self.resolver.resolve(docs, query_utc="2026-05-01T00:00:00Z", raise_on_cycle=False)
        self.assertEqual(len(res.active_docs), 0)
        self.assertEqual(res.blocked_revisions[0].reason_code, "BLOCKED_CYCLE")

    def test_half_open_boundary_invalidates_old_clause_at_exact_effective_end(self) -> None:
        docs = [
            {
                "doc_id": "SOP-OLD",
                "revision_id": "rev-old",
                "supersedes": [],
                "status": "active",
                "effective_start": "2025-06-01T00:00:00Z",
                "effective_end": "2026-06-01T00:00:00Z",
                "content": "old batching",
            },
            {
                "doc_id": "SOP-NEW",
                "revision_id": "rev-new",
                "supersedes": [],
                "status": "active",
                "effective_start": "2026-06-01T00:00:00Z",
                "effective_end": None,
                "content": "new batching",
            },
        ]
        # Before boundary: OLD active, NEW not yet active.
        before = self.resolver.resolve(docs, query_utc="2026-05-31T23:59:59Z")
        self.assertEqual([d["doc_id"] for d in before.active_docs], ["SOP-OLD"])

        # Exact boundary [start, end): OLD excluded, NEW active!
        exact = self.resolver.resolve(docs, query_utc="2026-06-01T00:00:00Z")
        self.assertEqual([d["doc_id"] for d in exact.active_docs], ["SOP-NEW"])
        self.assertEqual(exact.blocked_revisions[0].reason_code, "BLOCKED_EXPIRED_WINDOW")

    def test_superseded_and_revoked_revisions_are_excluded_from_active_pool(self) -> None:
        seed = load_json_file(ROOT / "configs" / "flash_sop_seed.json")["documents"]
        res = self.resolver.resolve(seed, query_utc="2026-12-06T08:00:00Z")
        active_ids = {d["doc_id"] for d in res.active_docs}
        self.assertIn("SOP-FS-101-R2", active_ids)
        self.assertNotIn("SOP-FS-101-R1", active_ids)

    def test_invalid_inverted_window_raises_validation_error(self) -> None:
        bad_docs = [
            {
                "doc_id": "SOP-BAD-WIN",
                "revision_id": "rev-bad",
                "supersedes": [],
                "status": "active",
                "effective_start": "2026-08-01T00:00:00Z",
                "effective_end": "2026-07-01T00:00:00Z",
                "content": "bad window",
            }
        ]
        with self.assertRaises(RevisionValidationError):
            self.resolver.resolve(bad_docs, query_utc="2026-07-15T00:00:00Z")

    def test_cache_hits_and_config_hash_invalidation(self) -> None:
        seed = load_json_file(ROOT / "configs" / "flash_sop_seed.json")["documents"]
        first = self.resolver.resolve(seed, query_utc="2026-12-06T08:00:00Z")
        second = self.resolver.resolve(seed, query_utc="2026-12-06T08:00:00Z")
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)

        self.resolver.invalidate_cache(new_config_hash="hash_v2")
        stats = self.resolver.cache_stats()
        self.assertEqual(stats["entries"], 0)
        self.assertEqual(stats["invalidations"], 1)
        third = self.resolver.resolve(seed, query_utc="2026-12-06T08:00:00Z")
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.config_hash, "hash_v2")

    def test_three_node_cycle_is_blocked_completely(self) -> None:
        docs = [
            {"doc_id": "D1", "revision_id": "r1", "supersedes": ["r2"], "status": "active", "effective_start": "2026-01-01T00:00:00Z", "effective_end": None},
            {"doc_id": "D2", "revision_id": "r2", "supersedes": ["r3"], "status": "active", "effective_start": "2026-01-01T00:00:00Z", "effective_end": None},
            {"doc_id": "D3", "revision_id": "r3", "supersedes": ["r1"], "status": "active", "effective_start": "2026-01-01T00:00:00Z", "effective_end": None},
        ]
        res = self.resolver.resolve(docs, query_utc="2026-05-01T00:00:00Z", raise_on_cycle=False)
        self.assertEqual(len(res.active_docs), 0)
        self.assertEqual(len(res.blocked_revisions), 3)


if __name__ == "__main__":
    unittest.main()
