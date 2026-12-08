"""Optimistic-locked edition vault with BEGIN IMMEDIATE and 3-module cache invalidation."""

from __future__ import annotations

import copy
import json
from typing import Any, Callable

from smelter_furnace_rag.charge_cite_ledger import ChargeCiteLedgerService
from smelter_furnace_rag.flash_rev_resolver import FlashRevResolverService
from smelter_furnace_rag.smelter_wal_db import (
    SmelterWalDatabase,
    canonical_json,
    compute_config_hash,
    utc_now_iso,
)
from smelter_furnace_rag.workshop_acl_pruner import WorkshopAclPrunerService

from .contracts import (
    EditionChangeReceipt,
    EditionState,
    EditionValidationError,
    EditionVersionRecord,
    StaleEditionVersionError,
)


class SmelterEditionVaultService:
    """Manage flash smelter SOP & ACL editions under SQLite WAL optimistic locking."""

    def __init__(
        self,
        db: SmelterWalDatabase,
        initial_policy: dict[str, Any],
        initial_corpus: dict[str, Any],
        acl_pruner: WorkshopAclPrunerService | None = None,
        rev_resolver: FlashRevResolverService | None = None,
        cite_ledger: ChargeCiteLedgerService | None = None,
    ) -> None:
        self.db = db
        self._acl_pruner = acl_pruner
        self._rev_resolver = rev_resolver
        self._cite_ledger = cite_ledger
        self._extra_listeners: list[tuple[str, Callable[[str, dict[str, Any], dict[str, Any]], None]]] = []
        self._bootstrap_if_empty(initial_policy=initial_policy, initial_corpus=initial_corpus)

    def bind_downstream(
        self,
        acl_pruner: WorkshopAclPrunerService | None = None,
        rev_resolver: FlashRevResolverService | None = None,
        cite_ledger: ChargeCiteLedgerService | None = None,
    ) -> None:
        """Bind or replace downstream module instances receiving cache invalidations."""
        if acl_pruner is not None:
            self._acl_pruner = acl_pruner
        if rev_resolver is not None:
            self._rev_resolver = rev_resolver
        if cite_ledger is not None:
            self._cite_ledger = cite_ledger

    def register_listener(
        self,
        module_name: str,
        callback: Callable[[str, dict[str, Any], dict[str, Any]], None],
    ) -> None:
        """Register an additional invalidation listener invoked on edition change."""
        self._extra_listeners.append((module_name, callback))

    @staticmethod
    def _validate_bundle(policy: dict[str, Any], corpus: dict[str, Any]) -> None:
        """Validate policy structure, corpus documents, and absence of active revision cycles."""
        if not isinstance(policy, dict) or not isinstance(policy.get("acl"), dict):
            raise EditionValidationError("Policy payload must contain 'acl' object")
        if not isinstance(corpus, dict) or not isinstance(corpus.get("documents"), list):
            raise EditionValidationError("Corpus payload must contain 'documents' list")
        docs = corpus["documents"]
        if not docs:
            raise EditionValidationError("Corpus documents list cannot be empty")
        cyclic_nodes, cycles = FlashRevResolverService.detect_cycles(docs)
        if cyclic_nodes:
            desc = ", ".join(" -> ".join(cyc) for cyc in cycles)
            raise EditionValidationError(f"Cannot publish SOP edition with cyclic revisions: {desc}")

    @staticmethod
    def bundle_hash(policy: dict[str, Any], corpus: dict[str, Any]) -> str:
        """Compute canonical config_hash combining ACL policy and SOP revision corpus."""
        return compute_config_hash({"policy": policy, "corpus": corpus})

    def _bootstrap_if_empty(self, initial_policy: dict[str, Any], initial_corpus: dict[str, Any]) -> None:
        """Seed version 1 inside BEGIN IMMEDIATE if edition_head is uninitialized."""
        self._validate_bundle(initial_policy, initial_corpus)
        config_hash = self.bundle_hash(initial_policy, initial_corpus)
        policy_key = str(initial_policy.get("policy_key") or "smelter_furnace_rag_default")
        now_iso = utc_now_iso()

        with self.db.immediate_transaction() as conn:
            head = conn.execute("SELECT active_version FROM edition_head WHERE singleton_id = 1;").fetchone()
            if head is not None:
                return
            conn.execute(
                """
                INSERT INTO edition_versions (
                    version, policy_key, config_hash, policy_json, corpus_json,
                    actor, reason, action, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    1,
                    policy_key,
                    config_hash,
                    canonical_json(initial_policy),
                    canonical_json(initial_corpus),
                    "system_bootstrap",
                    "Initial flash smelter SOP & ACL baseline",
                    "BOOTSTRAP",
                    now_iso,
                ),
            )
            conn.execute(
                """
                INSERT INTO edition_head (singleton_id, active_version, config_hash, updated_at)
                VALUES (1, 1, ?, ?);
                """,
                (config_hash, now_iso),
            )

    def get_state(self) -> EditionState:
        """Read current active edition version, config_hash, policy, corpus, and history."""
        conn = self.db.connect()
        try:
            head = conn.execute(
                "SELECT active_version, config_hash FROM edition_head WHERE singleton_id = 1;"
            ).fetchone()
            if head is None:
                raise EditionValidationError("edition_head is not initialized")
            rows = conn.execute(
                """
                SELECT version, policy_key, config_hash, policy_json, corpus_json,
                       actor, reason, action, created_at
                FROM edition_versions
                ORDER BY version ASC;
                """
            ).fetchall()
            history = tuple(
                EditionVersionRecord(
                    version=int(r["version"]),
                    policy_key=str(r["policy_key"]),
                    config_hash=str(r["config_hash"]),
                    policy=json.loads(str(r["policy_json"])),
                    corpus=json.loads(str(r["corpus_json"])),
                    actor=str(r["actor"]),
                    reason=str(r["reason"]),
                    action=str(r["action"]),
                    created_at=str(r["created_at"]),
                )
                for r in rows
            )
            active_ver = int(head["active_version"])
            active_rec = next((rec for rec in history if rec.version == active_ver), history[-1])
            return EditionState(
                active_version=active_ver,
                config_hash=str(head["config_hash"]),
                wal_mode=self.db.journal_mode(),
                policy=active_rec.policy,
                corpus=active_rec.corpus,
                history=history,
            )
        finally:
            conn.close()

    def _broadcast_invalidation(
        self,
        new_config_hash: str,
        new_policy: dict[str, Any],
        new_corpus: dict[str, Any],
    ) -> tuple[str, ...]:
        """Broadcast cache invalidation to workshop_acl_pruner, flash_rev_resolver, and charge_cite_ledger."""
        invalidated: list[str] = []
        if self._acl_pruner is not None:
            self._acl_pruner.invalidate_cache(
                new_config_hash=new_config_hash,
                acl_policy=new_policy.get("acl"),
            )
            invalidated.append("workshop_acl_pruner")
        if self._rev_resolver is not None:
            self._rev_resolver.invalidate_cache(new_config_hash=new_config_hash)
            invalidated.append("flash_rev_resolver")
        if self._cite_ledger is not None:
            self._cite_ledger.invalidate_cache(new_config_hash=new_config_hash)
            invalidated.append("charge_cite_ledger")
        for mod_name, callback in self._extra_listeners:
            callback(new_config_hash, new_policy, new_corpus)
            invalidated.append(mod_name)
        return tuple(invalidated)

    def publish_edition(
        self,
        expected_version: int,
        new_policy: dict[str, Any] | None = None,
        new_corpus: dict[str, Any] | None = None,
        actor: str = "chief_metallurgist",
        reason: str = "SOP edition publish",
        action: str = "PUBLISH",
    ) -> EditionChangeReceipt:
        """Publish an updated policy/corpus edition under BEGIN IMMEDIATE optimistic locking."""
        if not actor.strip():
            raise EditionValidationError("actor must be non-empty")
        now_iso = utc_now_iso()

        with self.db.immediate_transaction() as conn:
            head = conn.execute(
                "SELECT active_version, config_hash FROM edition_head WHERE singleton_id = 1;"
            ).fetchone()
            if head is None:
                raise EditionValidationError("edition_head missing")
            actual_version = int(head["active_version"])
            prev_hash = str(head["config_hash"])
            if int(expected_version) != actual_version:
                raise StaleEditionVersionError(
                    expected_version=int(expected_version),
                    actual_version=actual_version,
                )

            cur_row = conn.execute(
                "SELECT policy_json, corpus_json FROM edition_versions WHERE version = ?;",
                (actual_version,),
            ).fetchone()
            base_policy = json.loads(str(cur_row["policy_json"]))
            base_corpus = json.loads(str(cur_row["corpus_json"]))

            merged_policy = copy.deepcopy(new_policy) if new_policy is not None else base_policy
            merged_corpus = copy.deepcopy(new_corpus) if new_corpus is not None else base_corpus
            self._validate_bundle(merged_policy, merged_corpus)

            new_version = actual_version + 1
            new_hash = self.bundle_hash(merged_policy, merged_corpus)
            policy_key = str(merged_policy.get("policy_key") or "smelter_furnace_rag_default")

            conn.execute(
                """
                INSERT INTO edition_versions (
                    version, policy_key, config_hash, policy_json, corpus_json,
                    actor, reason, action, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    new_version,
                    policy_key,
                    new_hash,
                    canonical_json(merged_policy),
                    canonical_json(merged_corpus),
                    actor.strip(),
                    reason.strip() or action,
                    action,
                    now_iso,
                ),
            )
            conn.execute(
                """
                UPDATE edition_head
                SET active_version = ?, config_hash = ?, updated_at = ?
                WHERE singleton_id = 1;
                """,
                (new_version, new_hash, now_iso),
            )

        invalidated = self._broadcast_invalidation(new_hash, merged_policy, merged_corpus)
        return EditionChangeReceipt(
            action=action,
            previous_version=actual_version,
            new_version=new_version,
            previous_config_hash=prev_hash,
            new_config_hash=new_hash,
            actor=actor.strip(),
            reason=reason.strip() or action,
            invalidated_modules=invalidated,
            created_at=now_iso,
        )

    def revoke_revision(
        self,
        expected_version: int,
        doc_id: str | None = None,
        revision_id: str | None = None,
        actor: str = "chief_metallurgist",
        reason: str = "Revoke obsolete SOP revision",
    ) -> EditionChangeReceipt:
        """Mark a SOP revision or doc_id as revoked under optimistic lock and invalidate caches."""
        target_doc = (doc_id or "").strip()
        target_rev = (revision_id or "").strip()
        if not target_doc and not target_rev:
            raise EditionValidationError("Either doc_id or revision_id must be provided to revoke")

        state = self.get_state()
        if int(expected_version) != state.active_version:
            raise StaleEditionVersionError(
                expected_version=int(expected_version),
                actual_version=state.active_version,
            )

        updated_corpus = copy.deepcopy(state.corpus)
        matched = 0
        for doc in updated_corpus.get("documents", []):
            doc_match = target_doc and str(doc.get("doc_id") or "") == target_doc
            rev_match = target_rev and str(doc.get("revision_id") or "") == target_rev
            if doc_match or rev_match:
                doc["status"] = "revoked"
                matched += 1

        if matched == 0:
            raise EditionValidationError(
                f"No SOP document matched doc_id={target_doc!r}, revision_id={target_rev!r}"
            )

        return self.publish_edition(
            expected_version=expected_version,
            new_policy=None,
            new_corpus=updated_corpus,
            actor=actor,
            reason=reason,
            action="REVOKE",
        )
