"""SQLite WAL persisted special-clearance vault with strict (operator, zone, classification) scoping."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Callable

from smelter_furnace_rag.smelter_wal_db import (
    SmelterWalDatabase,
    canonical_json,
    utc_now_iso,
)

from .contracts import (
    ClearanceChangeReceipt,
    ClearanceGrant,
    ClearanceGrantError,
    ClearanceState,
)


class ClearanceGrantVaultService:
    """Manage scoped special-clearance grants; every ask reloads state when the head version advances."""

    def __init__(self, db: SmelterWalDatabase) -> None:
        self.db = db
        self._head_version = 0
        self._clearance_hash = ""
        self._active_index: dict[tuple[str, str, str], ClearanceGrant] = {}
        self._invalidations = 0
        self._listeners: list[Callable[[ClearanceState], None]] = []
        self._ensure_schema()
        self._reload(force=True)

    # ------------------------------------------------------------------ schema
    def _ensure_schema(self) -> None:
        """Create the monotonic clearance head and append-only grant ledger tables."""
        conn = self.db.connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS clearance_grants (
                    grant_id TEXT PRIMARY KEY,
                    operator_id TEXT NOT NULL,
                    user_role TEXT NOT NULL,
                    workshop_zone TEXT NOT NULL,
                    classification TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    granted_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    revoked_at TEXT,
                    revoke_reason TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_clearance_grants_lookup
                    ON clearance_grants (operator_id, workshop_zone, classification);

                CREATE TABLE IF NOT EXISTS clearance_head (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    head_version INTEGER NOT NULL,
                    clearance_hash TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
        finally:
            conn.close()

    # -------------------------------------------------------------- listeners
    def register_listener(self, callback: Callable[[ClearanceState], None]) -> None:
        """Register a callback invoked whenever the clearance head version advances."""
        self._listeners.append(callback)

    def _emit(self, state: ClearanceState) -> None:
        for callback in self._listeners:
            callback(state)

    # ---------------------------------------------------------------- loading
    @staticmethod
    def _compute_hash(active_grants: tuple[ClearanceGrant, ...]) -> str:
        """Deterministic SHA-256 over active grant scopes so caches can bind to the clearance state."""
        scope_rows = [
            [g.grant_id, g.operator_id, g.user_role, g.workshop_zone, g.classification]
            for g in active_grants
        ]
        return hashlib.sha256(canonical_json(scope_rows).encode("utf-8")).hexdigest()

    def _read_head(self, conn: Any) -> tuple[int, str]:
        row = conn.execute(
            "SELECT head_version, clearance_hash FROM clearance_head WHERE singleton_id = 1;"
        ).fetchone()
        if row is None:
            return 0, self._compute_hash(())
        return int(row["head_version"]), str(row["clearance_hash"])

    def _read_grants(self, conn: Any, active_only: bool) -> tuple[ClearanceGrant, ...]:
        rows = conn.execute(
            """
            SELECT grant_id, operator_id, user_role, workshop_zone, classification,
                   reason, granted_by, created_at, revoked_at, revoke_reason
            FROM clearance_grants
            ORDER BY created_at ASC, grant_id ASC;
            """
        ).fetchall()
        grants: list[ClearanceGrant] = []
        for row in rows:
            grant = ClearanceGrant(
                grant_id=str(row["grant_id"]),
                operator_id=str(row["operator_id"]),
                user_role=str(row["user_role"]),
                workshop_zone=str(row["workshop_zone"]),
                classification=str(row["classification"]),
                reason=str(row["reason"]),
                granted_by=str(row["granted_by"]),
                created_at=str(row["created_at"]),
                revoked_at=(str(row["revoked_at"]) if row["revoked_at"] is not None else None),
                revoke_reason=(str(row["revoke_reason"]) if row["revoke_reason"] is not None else None),
            )
            if active_only and not grant.active:
                continue
            grants.append(grant)
        return tuple(grants)

    def _reload(self, force: bool = False) -> ClearanceState:
        """Reload active grants from SQLite WAL; cheap head-version check keeps hot asks in sync."""
        conn = self.db.connect()
        try:
            head_version, head_hash = self._read_head(conn)
            if not force and head_version == self._head_version:
                return self.state()
            active = self._read_grants(conn, active_only=True)
        finally:
            conn.close()

        active_sorted = tuple(sorted(active, key=lambda g: (g.operator_id, g.workshop_zone, g.classification, g.grant_id)))
        new_hash = head_hash or self._compute_hash(active_sorted)
        changed = force or head_version != self._head_version or new_hash != self._clearance_hash
        self._head_version = head_version
        self._clearance_hash = new_hash
        self._active_index = {g.scope_key(): g for g in active_sorted}
        state = ClearanceState(
            head_version=head_version,
            clearance_hash=new_hash,
            active_grants=active_sorted,
        )
        if changed and self._head_version:
            self._emit(state)
        return state

    def sync(self) -> ClearanceState:
        """Check the persisted head version and hot-swap grants if another instance changed them."""
        return self._reload(force=False)

    def state(self) -> ClearanceState:
        """Return the current in-memory clearance state without touching SQLite."""
        return ClearanceState(
            head_version=self._head_version,
            clearance_hash=self._clearance_hash,
            active_grants=tuple(self._active_index.values()),
        )

    @property
    def head_version(self) -> int:
        """Expose the currently loaded head version."""
        return self._head_version

    @property
    def clearance_hash(self) -> str:
        """Expose the current active-grant content hash."""
        return self._clearance_hash

    def cache_stats(self) -> dict[str, Any]:
        """Return clearance cache diagnostics for edition/state endpoints."""
        return {
            "head_version": self._head_version,
            "clearance_hash": self._clearance_hash,
            "active_grants": len(self._active_index),
            "invalidations": self._invalidations,
        }

    # ------------------------------------------------------------ resolution
    def resolve_overrides(
        self,
        operator_id: str,
        workshop_zone: str,
        known_classifications: tuple[str, ...] | set[str] | tuple[str, ...],
    ) -> tuple[str, ...]:
        """Return the strictly scoped classification overrides granted to this operator/zone pair."""
        self.sync()
        operator = (operator_id or "").strip()
        zone = (workshop_zone or "").strip()
        allowed = {cls for cls in known_classifications if isinstance(cls, str)}
        matched = tuple(
            sorted(
                grant.classification
                for grant in self._active_index.values()
                if grant.operator_id == operator
                and grant.workshop_zone == zone
                and grant.classification in allowed
            )
        )
        return matched

    def list_grants(self, include_revoked: bool = True) -> tuple[ClearanceGrant, ...]:
        """List grant history (default includes revoked rows) for administration screens."""
        conn = self.db.connect()
        try:
            return self._read_grants(conn, active_only=not include_revoked)
        finally:
            conn.close()

    # ------------------------------------------------------------- mutations
    @staticmethod
    def _validate_scope(operator_id: str, user_role: str, workshop_zone: str, classification: str) -> None:
        if not operator_id or not operator_id.strip():
            raise ClearanceGrantError("operator_id must be non-empty")
        if not user_role or not user_role.strip():
            raise ClearanceGrantError("user_role must be non-empty")
        if not workshop_zone or not workshop_zone.strip():
            raise ClearanceGrantError("workshop_zone must be non-empty")
        if not classification or not classification.strip():
            raise ClearanceGrantError("classification must be non-empty")

    def grant(
        self,
        operator_id: str,
        user_role: str,
        workshop_zone: str,
        classification: str,
        granted_by: str,
        reason: str,
        known_classifications: set[str] | None = None,
    ) -> ClearanceChangeReceipt:
        """Insert an active grant inside BEGIN IMMEDIATE; duplicate active scopes are rejected."""
        self._validate_scope(operator_id, user_role, workshop_zone, classification)
        operator_id = operator_id.strip()
        user_role = user_role.strip()
        workshop_zone = workshop_zone.strip()
        classification = classification.strip()
        if known_classifications is not None and classification not in known_classifications:
            raise ClearanceGrantError(
                f"classification {classification!r} is not declared in the ACL classification matrix"
            )
        if not granted_by or not granted_by.strip():
            raise ClearanceGrantError("granted_by must be non-empty")
        if not reason or not reason.strip():
            raise ClearanceGrantError("reason must be non-empty")

        now_iso = utc_now_iso()
        grant_id = f"CG-{uuid.uuid4().hex[:12].upper()}"
        with self.db.immediate_transaction() as conn:
            head_version, _ = self._read_head(conn)
            active = self._read_grants(conn, active_only=True)
            if any(
                g.operator_id == operator_id
                and g.workshop_zone == workshop_zone
                and g.classification == classification
                for g in active
            ):
                raise ClearanceGrantError(
                    f"Active clearance already exists for operator={operator_id}, "
                    f"zone={workshop_zone}, classification={classification}"
                )

            conn.execute(
                """
                INSERT INTO clearance_grants (
                    grant_id, operator_id, user_role, workshop_zone, classification,
                    reason, granted_by, created_at, revoked_at, revoke_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL);
                """,
                (
                    grant_id,
                    operator_id,
                    user_role,
                    workshop_zone,
                    classification,
                    reason.strip(),
                    granted_by.strip(),
                    now_iso,
                ),
            )

            new_active = tuple(
                sorted(
                    [g for g in active]
                    + [
                        ClearanceGrant(
                            grant_id=grant_id,
                            operator_id=operator_id,
                            user_role=user_role,
                            workshop_zone=workshop_zone,
                            classification=classification,
                            reason=reason.strip(),
                            granted_by=granted_by.strip(),
                            created_at=now_iso,
                        )
                    ],
                    key=lambda g: (g.operator_id, g.workshop_zone, g.classification, g.grant_id),
                )
            )
            new_version = head_version + 1
            new_hash = self._compute_hash(new_active)
            self._upsert_head(conn, new_version, new_hash, now_iso)

        state = self._reload(force=True)
        self._invalidations += 1
        return ClearanceChangeReceipt(
            action="GRANT",
            grant_id=grant_id,
            operator_id=operator_id,
            workshop_zone=workshop_zone,
            classification=classification,
            clearance_version=state.head_version,
            clearance_hash=state.clearance_hash,
            actor=granted_by.strip(),
            reason=reason.strip(),
            created_at=now_iso,
        )

    def revoke(
        self,
        operator_id: str,
        workshop_zone: str,
        classification: str,
        revoked_by: str,
        reason: str,
    ) -> ClearanceChangeReceipt:
        """Revoke the active grant matching the exact scope triple; missing scopes raise an error."""
        operator_id = operator_id.strip()
        workshop_zone = workshop_zone.strip()
        classification = classification.strip()
        if not operator_id:
            raise ClearanceGrantError("operator_id must be non-empty")
        if not workshop_zone:
            raise ClearanceGrantError("workshop_zone must be non-empty")
        if not classification:
            raise ClearanceGrantError("classification must be non-empty")
        if not revoked_by or not revoked_by.strip():
            raise ClearanceGrantError("revoked_by must be non-empty")
        if not reason or not reason.strip():
            raise ClearanceGrantError("reason must be non-empty")

        now_iso = utc_now_iso()
        with self.db.immediate_transaction() as conn:
            head_version, _ = self._read_head(conn)
            active = self._read_grants(conn, active_only=True)
            target = next(
                (
                    g
                    for g in active
                    if g.operator_id == operator_id
                    and g.workshop_zone == workshop_zone
                    and g.classification == classification
                ),
                None,
            )
            if target is None:
                raise ClearanceGrantError(
                    f"No active clearance matches operator={operator_id}, "
                    f"zone={workshop_zone}, classification={classification}"
                )

            cur = conn.execute(
                """
                UPDATE clearance_grants
                SET revoked_at = ?, revoke_reason = ?
                WHERE grant_id = ? AND revoked_at IS NULL;
                """,
                (now_iso, reason.strip(), target.grant_id),
            )
            if cur.rowcount != 1:
                raise ClearanceGrantError(f"Revocation update affected {cur.rowcount} rows for {target.grant_id}")

            new_active = tuple(g for g in active if g.grant_id != target.grant_id)
            new_version = head_version + 1
            new_hash = self._compute_hash(new_active)
            self._upsert_head(conn, new_version, new_hash, now_iso)

        state = self._reload(force=True)
        self._invalidations += 1
        return ClearanceChangeReceipt(
            action="REVOKE",
            grant_id=target.grant_id,
            operator_id=operator_id,
            workshop_zone=workshop_zone,
            classification=classification,
            clearance_version=state.head_version,
            clearance_hash=state.clearance_hash,
            actor=revoked_by.strip(),
            reason=reason.strip(),
            created_at=now_iso,
        )

    @staticmethod
    def _upsert_head(conn: Any, version: int, clearance_hash: str, now_iso: str) -> None:
        """Insert or replace the singleton clearance head row inside an open transaction."""
        conn.execute(
            """
            INSERT INTO clearance_head (singleton_id, head_version, clearance_hash, updated_at)
            VALUES (1, ?, ?, ?)
            ON CONFLICT(singleton_id) DO UPDATE SET
                head_version = excluded.head_version,
                clearance_hash = excluded.clearance_hash,
                updated_at = excluded.updated_at;
            """,
            (version, clearance_hash, now_iso),
        )

    def export_grants_json(self) -> dict[str, Any]:
        """Export full grant history plus head metadata for offline audit."""
        conn = self.db.connect()
        try:
            head_version, head_hash = self._read_head(conn)
            grants = self._read_grants(conn, active_only=False)
        finally:
            conn.close()
        return {
            "exported_at": utc_now_iso(),
            "head_version": head_version,
            "clearance_hash": head_hash,
            "grants": [g.to_dict() for g in grants],
        }
