"""Contractor-safe maintenance checklist assembler with pre-retrieval overreach interception."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Sequence

from smelter_furnace_rag.workshop_acl_pruner import AclBlockedRecord, AclBlockedStepRecord

from .contracts import (
    MaintenanceChecklistError,
    MaintenanceChecklistReport,
    MaintenanceStep,
    OverreachInterceptRecord,
)

_CJK_RE = re.compile(r"[一-鿿]")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.#/_-][a-z0-9]+)*%?")
# Topic vocabulary that marks an inquiry as reaching into confidential batching/control territory.
_OVERREACH_TOPIC_TERMS: tuple[str, ...] = (
    "保密配料",
    "熔剂系数",
    "高砷高铋",
    "石灰石",
    "氧料比",
    "硅铁比",
    "冰铜品位",
    "富氧浓度",
    "精矿喷嘴",
    "分配风",
    "反应塔",
    "氧枪调节阀",
)
# Bounded hot-query cache so repeated asks on a 10k corpus stay O(1); tied to ACL invalidations.
_HOT_CACHE_LIMIT = 256


class MaintenanceChecklistService:
    """Build executable public checklists and detect follow-up probes into pruned secret content."""

    def __init__(self, overreach_terms: Sequence[str] | None = None) -> None:
        terms = tuple(overreach_terms) if overreach_terms is not None else _OVERREACH_TOPIC_TERMS
        self._overreach_terms = tuple(sorted(set(terms), key=lambda t: (-len(t), t)))
        self._cache: dict[str, MaintenanceChecklistReport] = {}
        self._hits = 0
        self._misses = 0
        self._invalidations = 0

    def invalidate_cache(self) -> None:
        """Drop cached sheets when ACL/clearance state changes so new permissions take effect."""
        self._cache.clear()
        self._invalidations += 1

    def cache_stats(self) -> dict[str, Any]:
        """Return hot-cache diagnostics for edition/state endpoints."""
        return {
            "entries": len(self._cache),
            "hits": self._hits,
            "misses": self._misses,
            "invalidations": self._invalidations,
        }

    @staticmethod
    def _cache_key(
        query_terms: Sequence[str],
        acl_fingerprint: str,
    ) -> str:
        """Bind the hot sheet to the ACL output fingerprint and query terms (compact O(1) key)."""
        raw = json.dumps(
            [list(query_terms), acl_fingerprint],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _feature_set(text: str) -> set[str]:
        """Extract domain phrases, ASCII tokens, and CJK bigrams for lexical touch detection."""
        lowered = str(text or "").lower()
        feats: set[str] = set()
        for token in _ASCII_TOKEN_RE.findall(lowered):
            feats.add(token)
        cjk_chars = _CJK_RE.findall(lowered)
        for idx in range(len(cjk_chars) - 1):
            feats.add(cjk_chars[idx] + cjk_chars[idx + 1])
        return feats

    def _topic_terms_in(self, text: str) -> set[str]:
        """Return the confidential-topic vocabulary present in a query."""
        lowered = str(text or "").lower()
        return {term for term in self._overreach_terms if term.lower() in lowered}

    @staticmethod
    def _step_identity_terms(step_id: str) -> set[str]:
        """Derive lexical anchors from a step id (e.g. FS-MIX-02 -> fs, mix, 02, mix-02)."""
        feats: set[str] = set()
        for token in re.findall(r"[a-z0-9]+", step_id.lower()):
            feats.add(token)
        feats.add(step_id.lower())
        return feats

    @staticmethod
    def _coerce_step(doc: dict[str, Any], raw: dict[str, Any]) -> MaintenanceStep:
        """Validate and convert an already-permitted step payload into an executable contract."""
        step_id = str(raw.get("step_id") or "").strip()
        if not step_id:
            raise MaintenanceChecklistError(
                f"maintenance step in doc {doc.get('doc_id')} is missing step_id"
            )
        instruction = str(raw.get("instruction") or raw.get("text") or "").strip()
        if not instruction:
            raise MaintenanceChecklistError(f"maintenance step {step_id} is missing instruction text")
        return MaintenanceStep(
            step_id=step_id,
            doc_id=str(doc.get("doc_id") or ""),
            clause_code=str(doc.get("clause_code") or ""),
            title=str(doc.get("title") or ""),
            instruction=instruction,
            classification=str(raw.get("classification") or doc.get("classification") or ""),
            safety_limits=dict(raw.get("safety_limits") or {}),
            depends_on_secret=bool(raw.get("depends_on_secret", False)),
        )

    def render_checklist(self, steps: Sequence[MaintenanceStep]) -> str:
        """Render a contractor-facing numbered checklist with citation and safety limits."""
        lines: list[str] = []
        for idx, step in enumerate(steps, start=1):
            limits = "；".join(f"{key}={val}" for key, val in sorted(step.safety_limits.items()))
            limit_suffix = f"（安全限值：{limits}）" if limits else ""
            lines.append(
                f"[ ] {idx}. {step.instruction}{limit_suffix} 依据[{step.doc_id}/{step.step_id}]"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------- interception
    def detect_intercepts(
        self,
        query_terms: Sequence[str],
        blocked_docs: Sequence[AclBlockedRecord],
        blocked_steps: Sequence[AclBlockedStepRecord],
    ) -> tuple[OverreachInterceptRecord, ...]:
        """Detect lexical touches into pruned docs/steps without ever exposing their secret text."""
        query_text = " ".join(str(term) for term in query_terms)
        query_feats = self._feature_set(query_text)
        query_topics = self._topic_terms_in(query_text)
        intercepts: list[OverreachInterceptRecord] = []
        seen_keys: set[tuple[str, str]] = set()

        def _record(
            target_type: str,
            target_id: str,
            doc_id: str,
            classification: str,
            rule_id: str,
            reason: str,
            matched: set[str],
        ) -> None:
            key = (target_type, target_id or doc_id)
            if key in seen_keys or not matched:
                return
            seen_keys.add(key)
            intercepts.append(
                OverreachInterceptRecord(
                    target_type=target_type,
                    target_id=target_id,
                    doc_id=doc_id,
                    classification=classification,
                    matched_rule_id=rule_id,
                    matched_terms=tuple(sorted(matched)),
                    reason=reason,
                )
            )

        # Blocked whole-document probes: only id/topic metadata is inspected, never doc content.
        for rec in blocked_docs:
            id_feats = self._feature_set(rec.doc_id)
            matched = query_topics | (query_feats & id_feats)
            _record(
                target_type="document",
                target_id=rec.doc_id,
                doc_id=rec.doc_id,
                classification=rec.classification,
                rule_id=rec.matched_rule_id,
                reason=rec.reason,
                matched=matched,
            )

        # Blocked step probes: step ids plus the confidential topic vocabulary.
        for rec in blocked_steps:
            id_feats = self._step_identity_terms(rec.step_id) | self._feature_set(rec.step_id)
            matched = query_topics | (query_feats & id_feats)
            _record(
                target_type="step",
                target_id=rec.step_id,
                doc_id=rec.doc_id,
                classification=rec.classification,
                rule_id=rec.matched_rule_id,
                reason=rec.reason,
                matched=matched,
            )

        return tuple(intercepts)

    # --------------------------------------------------------------- assembly
    def build_report(
        self,
        query_terms: Sequence[str],
        permitted_docs: Sequence[dict[str, Any]],
        blocked_docs: Sequence[AclBlockedRecord],
        blocked_steps: Sequence[AclBlockedStepRecord],
        acl_fingerprint: str,
    ) -> MaintenanceChecklistReport:
        """Assemble the issuable public checklist and classify the overreach posture."""
        key = self._cache_key(query_terms, acl_fingerprint)
        cached = self._cache.get(key)
        if cached is not None:
            self._hits += 1
            return cached
        self._misses += 1

        query_feats = self._feature_set(" ".join(str(t) for t in query_terms))

        issued: list[MaintenanceStep] = []
        for doc in permitted_docs:
            raw_steps = doc.get("maintenance_steps")
            # Documents without maintenance cards cannot contribute steps; skip them cheaply.
            if not isinstance(raw_steps, list):
                continue
            for raw in raw_steps:
                if not isinstance(raw, dict):
                    continue
                step = self._coerce_step(doc, raw)
                issued.append(step)

        # Rank steps by lexical relevance so the most applicable public steps lead the sheet.
        def relevance(step: MaintenanceStep) -> tuple[int, str]:
            step_feats = self._feature_set(f"{step.step_id} {step.instruction} {step.title}")
            return (len(query_feats & step_feats), step.step_id)

        issued_sorted = sorted(issued, key=relevance, reverse=True)
        intercepts = self.detect_intercepts(query_terms, blocked_docs, blocked_steps)
        touched = len(intercepts) > 0

        if not issued_sorted:
            decision = "REFUSE"
            checklist_text = ""
        elif touched:
            decision = "PARTIAL_ISSUE"
            checklist_text = self.render_checklist(issued_sorted)
        else:
            decision = "ISSUE"
            checklist_text = self.render_checklist(issued_sorted)

        report = MaintenanceChecklistReport(
            decision=decision,
            checklist_text=checklist_text,
            issued_steps=tuple(issued_sorted),
            blocked_step_records=tuple(blocked_steps),
            overreach_intercepts=intercepts,
            touched_overreach=touched,
            public_step_count=len(issued_sorted),
            blocked_step_count=len(blocked_steps),
        )
        if len(self._cache) >= _HOT_CACHE_LIMIT:
            # Simple FIFO eviction keeps the hot cache bounded regardless of corpus size.
            oldest = next(iter(self._cache))
            self._cache.pop(oldest, None)
        self._cache[key] = report
        return report
