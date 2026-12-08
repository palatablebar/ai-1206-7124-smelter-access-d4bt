"""SHA-256 hash-chained ledger service with config_hash cache and atomic JSON export."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
import uuid

from smelter_furnace_rag.smelter_wal_db import (
    SmelterWalDatabase,
    atomic_write_json,
    canonical_json,
    utc_now_iso,
)

from .contracts import ChainVerificationResult, LedgerEntry, LedgerError

GENESIS_HASH = "GENESIS_SMELTER_CITE_LEDGER_7124"


class ChargeCiteLedgerService:
    """Persist and verify SHA-256 chained checklist, refusal, and ACL interception entries."""

    def __init__(self, db: SmelterWalDatabase, config_hash: str) -> None:
        self.db = db
        self._config_hash = config_hash
        self._summary_cache: dict[str, dict[str, Any]] = {}
        self._hits = 0
        self._misses = 0
        self._invalidations = 0

    @property
    def config_hash(self) -> str:
        """Return currently bound policy/edition config_hash."""
        return self._config_hash

    def invalidate_cache(self, new_config_hash: str | None = None) -> None:
        """Invalidate cached ledger summaries when edition vault updates config_hash."""
        self._summary_cache.clear()
        self._invalidations += 1
        if new_config_hash:
            self._config_hash = new_config_hash

    def cache_stats(self) -> dict[str, Any]:
        """Return cache metrics and current bound config_hash."""
        return {
            "config_hash": self._config_hash,
            "entries": len(self._summary_cache),
            "hits": self._hits,
            "misses": self._misses,
            "invalidations": self._invalidations,
        }

    @staticmethod
    def compute_entry_hash(
        entry_id: str,
        event_type: str,
        config_hash: str,
        user_role: str,
        workshop_zone: str,
        decision: str,
        payload: dict[str, Any],
        prev_hash: str,
        created_at: str,
    ) -> str:
        """Compute deterministic SHA-256 hash linking an entry to prev_hash."""
        envelope = {
            "entry_id": entry_id,
            "event_type": event_type,
            "config_hash": config_hash,
            "user_role": user_role,
            "workshop_zone": workshop_zone,
            "decision": decision,
            "payload": payload,
            "prev_hash": prev_hash,
            "created_at": created_at,
        }
        return hashlib.sha256(canonical_json(envelope).encode("utf-8")).hexdigest()

    def record_event(
        self,
        event_type: str,
        user_role: str,
        workshop_zone: str,
        decision: str,
        payload: dict[str, Any],
        config_hash: str | None = None,
    ) -> LedgerEntry:
        """Append a hash-chained event inside a BEGIN IMMEDIATE WAL transaction."""
        if not event_type.strip():
            raise LedgerError("event_type cannot be empty")
        active_hash = config_hash or self._config_hash
        entry_id = f"CL-{uuid.uuid4().hex[:12].upper()}"
        created_at = utc_now_iso()
        payload_copy = json.loads(canonical_json(payload))

        with self.db.immediate_transaction() as conn:
            last_row = conn.execute(
                "SELECT entry_hash FROM cite_ledger_entries ORDER BY seq_id DESC LIMIT 1;"
            ).fetchone()
            prev_hash = str(last_row["entry_hash"]) if last_row else GENESIS_HASH
            entry_hash = self.compute_entry_hash(
                entry_id=entry_id,
                event_type=event_type.strip(),
                config_hash=active_hash,
                user_role=user_role.strip() or "unknown",
                workshop_zone=workshop_zone.strip() or "unknown",
                decision=decision.strip() or "UNKNOWN",
                payload=payload_copy,
                prev_hash=prev_hash,
                created_at=created_at,
            )
            cur = conn.execute(
                """
                INSERT INTO cite_ledger_entries (
                    entry_id, event_type, config_hash, user_role, workshop_zone,
                    decision, payload_json, prev_hash, entry_hash, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    entry_id,
                    event_type.strip(),
                    active_hash,
                    user_role.strip() or "unknown",
                    workshop_zone.strip() or "unknown",
                    decision.strip() or "UNKNOWN",
                    canonical_json(payload_copy),
                    prev_hash,
                    entry_hash,
                    created_at,
                ),
            )
            seq_id = int(cur.lastrowid)

        self._summary_cache.clear()
        return LedgerEntry(
            seq_id=seq_id,
            entry_id=entry_id,
            event_type=event_type.strip(),
            config_hash=active_hash,
            user_role=user_role.strip() or "unknown",
            workshop_zone=workshop_zone.strip() or "unknown",
            decision=decision.strip() or "UNKNOWN",
            payload=payload_copy,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            created_at=created_at,
        )

    def list_entries(self, limit: int = 100) -> list[LedgerEntry]:
        """Fetch ordered ledger entries from SQLite WAL."""
        conn = self.db.connect()
        try:
            rows = conn.execute(
                """
                SELECT seq_id, entry_id, event_type, config_hash, user_role,
                       workshop_zone, decision, payload_json, prev_hash, entry_hash, created_at
                FROM cite_ledger_entries
                ORDER BY seq_id ASC
                LIMIT ?;
                """,
                (int(limit),),
            ).fetchall()
            return [
                LedgerEntry(
                    seq_id=int(row["seq_id"]),
                    entry_id=str(row["entry_id"]),
                    event_type=str(row["event_type"]),
                    config_hash=str(row["config_hash"]),
                    user_role=str(row["user_role"]),
                    workshop_zone=str(row["workshop_zone"]),
                    decision=str(row["decision"]),
                    payload=json.loads(str(row["payload_json"])),
                    prev_hash=str(row["prev_hash"]),
                    entry_hash=str(row["entry_hash"]),
                    created_at=str(row["created_at"]),
                )
                for row in rows
            ]
        finally:
            conn.close()

    def verify_chain(self) -> ChainVerificationResult:
        """Recompute and verify every link and SHA-256 digest in the ledger."""
        entries = self.list_entries(limit=100000)
        if not entries:
            return ChainVerificationResult(
                valid=True,
                total_entries=0,
                head_hash=GENESIS_HASH,
                broken_at_seq=None,
                detail="台账为空，创世锚点完好",
                config_hash=self._config_hash,
            )

        expected_prev = GENESIS_HASH
        for entry in entries:
            if entry.prev_hash != expected_prev:
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(entries),
                    head_hash=entries[-1].entry_hash,
                    broken_at_seq=entry.seq_id,
                    detail=f"seq_id={entry.seq_id} prev_hash 断裂",
                    config_hash=self._config_hash,
                )
            recomputed = self.compute_entry_hash(
                entry_id=entry.entry_id,
                event_type=entry.event_type,
                config_hash=entry.config_hash,
                user_role=entry.user_role,
                workshop_zone=entry.workshop_zone,
                decision=entry.decision,
                payload=entry.payload,
                prev_hash=entry.prev_hash,
                created_at=entry.created_at,
            )
            if recomputed != entry.entry_hash:
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(entries),
                    head_hash=entries[-1].entry_hash,
                    broken_at_seq=entry.seq_id,
                    detail=f"seq_id={entry.seq_id} entry_hash 校验不一致（存在篡改）",
                    config_hash=self._config_hash,
                )
            expected_prev = entry.entry_hash

        return ChainVerificationResult(
            valid=True,
            total_entries=len(entries),
            head_hash=entries[-1].entry_hash,
            broken_at_seq=None,
            detail="SHA-256 哈希链完整校验通过",
            config_hash=self._config_hash,
        )

    def summarize_cached(self) -> dict[str, Any]:
        """Return config_hash-bound summary of ledger counts and chain verification."""
        cached = self._summary_cache.get(self._config_hash)
        if cached is not None:
            self._hits += 1
            return {**cached, "cache_hit": True}

        self._misses += 1
        verification = self.verify_chain()
        entries = self.list_entries(limit=10000)
        summary = {
            "config_hash": self._config_hash,
            "verification": verification.to_dict(),
            "entries": [e.to_dict() for e in entries],
            "cache_hit": False,
        }
        self._summary_cache[self._config_hash] = summary
        return summary

    def export_atomic_json(self, target_path: Path | str) -> Path:
        """Atomically export the verified ledger snapshot using fsync + os.replace."""
        verification = self.verify_chain()
        if not verification.valid:
            raise LedgerError(f"Refusing export on corrupted ledger chain: {verification.detail}")
        snapshot = {
            "exported_at": utc_now_iso(),
            "config_hash": self._config_hash,
            "verification": verification.to_dict(),
            "entries": [e.to_dict() for e in self.list_entries(limit=100000)],
        }
        return atomic_write_json(target_path, snapshot)
