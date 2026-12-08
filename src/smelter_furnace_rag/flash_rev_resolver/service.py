"""SOP revision DAG validator (Tarjan SCC + DFS) and UTC half-open [start, end) resolver."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from typing import Any, Sequence

from smelter_furnace_rag.smelter_wal_db import parse_utc_timestamp

from .contracts import (
    BlockedRevisionRecord,
    RevisionCycleError,
    RevisionResolveResult,
    RevisionValidationError,
)


class FlashRevResolverService:
    """Resolve active flash furnace SOP revisions while blocking cycles and expired sections."""

    def __init__(self, config_hash: str) -> None:
        self._config_hash = config_hash
        self._cache: dict[tuple[str, str, bool, str], RevisionResolveResult] = {}
        self._hits = 0
        self._misses = 0
        self._invalidations = 0

    @property
    def config_hash(self) -> str:
        """Return currently bound config_hash."""
        return self._config_hash

    def invalidate_cache(self, new_config_hash: str | None = None) -> None:
        """Clear cached revision resolution snapshots when editions change."""
        self._cache.clear()
        self._invalidations += 1
        if new_config_hash:
            self._config_hash = new_config_hash

    def cache_stats(self) -> dict[str, Any]:
        """Return cache hit/miss counters and bound config_hash."""
        return {
            "config_hash": self._config_hash,
            "entries": len(self._cache),
            "hits": self._hits,
            "misses": self._misses,
            "invalidations": self._invalidations,
        }

    @staticmethod
    def _docs_fingerprint(documents: Sequence[dict[str, Any]]) -> str:
        """Compute deterministic hash of revision metadata for safe caching."""
        summary = [
            {
                "doc_id": d.get("doc_id"),
                "revision_id": d.get("revision_id"),
                "supersedes": d.get("supersedes", []),
                "status": d.get("status", "active"),
                "effective_start": d.get("effective_start"),
                "effective_end": d.get("effective_end"),
            }
            for d in documents
        ]
        encoded = json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def detect_cycles(documents: Sequence[dict[str, Any]]) -> tuple[set[str], tuple[tuple[str, ...], ...]]:
        """Detect cyclic revision edges using Tarjan SCC and DFS cycle extraction."""
        adj: dict[str, list[str]] = {}
        for doc in documents:
            rev_id = str(doc.get("revision_id") or "").strip()
            if not rev_id:
                raise RevisionValidationError(f"Document {doc.get('doc_id')} missing revision_id")
            parents = [str(p).strip() for p in doc.get("supersedes", []) if str(p).strip()]
            adj.setdefault(rev_id, [])
            for parent in parents:
                adj[rev_id].append(parent)
                adj.setdefault(parent, [])

        index_counter = 0
        indices: dict[str, int] = {}
        lowlink: dict[str, int] = {}
        stack: list[str] = []
        on_stack: set[str] = set()
        cyclic_nodes: set[str] = set()
        sccs: list[tuple[str, ...]] = []

        def strongconnect(node: str) -> None:
            nonlocal index_counter
            indices[node] = index_counter
            lowlink[node] = index_counter
            index_counter += 1
            stack.append(node)
            on_stack.add(node)

            for nxt in sorted(adj.get(node, ())):
                if nxt not in indices:
                    strongconnect(nxt)
                    lowlink[node] = min(lowlink[node], lowlink[nxt])
                elif nxt in on_stack:
                    lowlink[node] = min(lowlink[node], indices[nxt])

            if lowlink[node] == indices[node]:
                comp: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    comp.append(w)
                    if w == node:
                        break
                has_self_loop = len(comp) == 1 and node in adj.get(node, ())
                if len(comp) > 1 or has_self_loop:
                    ordered = tuple(reversed(comp))
                    sccs.append(ordered)
                    cyclic_nodes.update(comp)

        for rev_id in sorted(adj):
            if rev_id not in indices:
                strongconnect(rev_id)

        return cyclic_nodes, tuple(sccs)

    @staticmethod
    def is_within_half_open_window(
        query_dt: datetime,
        effective_start: str,
        effective_end: str | None,
    ) -> tuple[bool, str]:
        """Evaluate strict UTC half-open interval [effective_start, effective_end)."""
        start_dt = parse_utc_timestamp(effective_start)
        end_dt = parse_utc_timestamp(effective_end) if effective_end else None

        if end_dt is not None and start_dt >= end_dt:
            raise RevisionValidationError(
                f"Invalid half-open window [{effective_start}, {effective_end}): start >= end"
            )

        if query_dt < start_dt:
            return False, f"尚未生效：查询时刻 {query_dt.isoformat()} 早于生效起点 {start_dt.isoformat()}"
        if end_dt is not None and query_dt >= end_dt:
            return False, f"已过半开失效边界：查询时刻 {query_dt.isoformat()} >= 截止时刻 {end_dt.isoformat()}"
        return True, "在有效半开时间窗内"

    def resolve(
        self,
        documents: Sequence[dict[str, Any]],
        query_utc: str,
        raise_on_cycle: bool = False,
    ) -> RevisionResolveResult:
        """Resolve non-cyclic, non-superseded, active revisions valid at query_utc."""
        query_dt = parse_utc_timestamp(query_utc)
        query_key = query_dt.isoformat().replace("+00:00", "Z")
        docs_fp = self._docs_fingerprint(documents)
        cache_key = (self._config_hash, query_key, raise_on_cycle, docs_fp)

        cached = self._cache.get(cache_key)
        if cached is not None:
            self._hits += 1
            return RevisionResolveResult(
                config_hash=cached.config_hash,
                query_utc=cached.query_utc,
                active_docs=cached.active_docs,
                blocked_revisions=cached.blocked_revisions,
                detected_cycles=cached.detected_cycles,
                superseded_revisions=cached.superseded_revisions,
                cache_hit=True,
            )

        self._misses += 1
        cyclic_nodes, detected_cycles = self.detect_cycles(documents)
        if cyclic_nodes and raise_on_cycle:
            cycle_desc = ", ".join(" -> ".join(c) for c in detected_cycles)
            raise RevisionCycleError(
                f"Detected cyclic SOP revision dependency: {cycle_desc}",
                cycles=detected_cycles,
            )

        # Collect parent revisions superseded by valid active non-cyclic documents.
        superseded_ids: set[str] = set()
        for doc in documents:
            rev_id = str(doc.get("revision_id") or "").strip()
            status = str(doc.get("status") or "active").strip().lower()
            if rev_id in cyclic_nodes or status != "active":
                continue
            start_str = str(doc.get("effective_start") or "")
            end_raw = doc.get("effective_end")
            end_str = str(end_raw) if end_raw else None
            in_window, _ = self.is_within_half_open_window(query_dt, start_str, end_str)
            if in_window:
                for parent in doc.get("supersedes", []):
                    parent_id = str(parent).strip()
                    if parent_id and parent_id != rev_id:
                        superseded_ids.add(parent_id)

        active_docs: list[dict[str, Any]] = []
        blocked: list[BlockedRevisionRecord] = []

        for doc in documents:
            doc_id = str(doc.get("doc_id") or "").strip()
            rev_id = str(doc.get("revision_id") or "").strip()
            status = str(doc.get("status") or "active").strip().lower()
            start_str = str(doc.get("effective_start") or "")
            end_raw = doc.get("effective_end")
            end_str = str(end_raw) if end_raw else None

            if rev_id in cyclic_nodes:
                blocked.append(
                    BlockedRevisionRecord(
                        doc_id=doc_id,
                        revision_id=rev_id,
                        reason_code="BLOCKED_CYCLE",
                        detail=f"修订 {rev_id} 处于循环修订边中，已阻断进入检索池",
                        effective_start=start_str,
                        effective_end=end_str,
                    )
                )
                continue

            if status == "revoked":
                blocked.append(
                    BlockedRevisionRecord(
                        doc_id=doc_id,
                        revision_id=rev_id,
                        reason_code="BLOCKED_REVOKED",
                        detail=f"修订 {rev_id} 已人工声明作废",
                        effective_start=start_str,
                        effective_end=end_str,
                    )
                )
                continue

            if status == "superseded" or rev_id in superseded_ids:
                blocked.append(
                    BlockedRevisionRecord(
                        doc_id=doc_id,
                        revision_id=rev_id,
                        reason_code="BLOCKED_SUPERSEDED",
                        detail=f"修订 {rev_id} 已被新版规程替代作废",
                        effective_start=start_str,
                        effective_end=end_str,
                    )
                )
                continue

            in_window, window_msg = self.is_within_half_open_window(query_dt, start_str, end_str)
            if not in_window:
                blocked.append(
                    BlockedRevisionRecord(
                        doc_id=doc_id,
                        revision_id=rev_id,
                        reason_code="BLOCKED_EXPIRED_WINDOW",
                        detail=window_msg,
                        effective_start=start_str,
                        effective_end=end_str,
                    )
                )
                continue

            active_docs.append(dict(doc))

        result = RevisionResolveResult(
            config_hash=self._config_hash,
            query_utc=query_key,
            active_docs=tuple(active_docs),
            blocked_revisions=tuple(blocked),
            detected_cycles=detected_cycles,
            superseded_revisions=tuple(sorted(superseded_ids)),
            cache_hit=False,
        )
        self._cache[cache_key] = result
        return result
