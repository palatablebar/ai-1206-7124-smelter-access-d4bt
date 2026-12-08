"""Workshop process-classification ACL pruner with config_hash-bound cache."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Sequence

from .contracts import (
    AclBlockedRecord,
    AclBlockedStepRecord,
    AclPolicyError,
    AclPruneResult,
    AclRule,
    WorkshopAccessContext,
)

SPECIAL_GRANT_RULE_ID = "SPECIAL_CLEARANCE_GRANT"


class WorkshopAclPrunerService:
    """Filter flash-furnace SOP documents by workshop classification before retrieval."""

    def __init__(self, acl_policy: dict[str, Any], config_hash: str) -> None:
        self._config_hash = ""
        self._levels: dict[str, int] = {}
        self._roles: dict[str, dict[str, Any]] = {}
        self._rules: tuple[AclRule, ...] = ()
        self._cache: dict[
            tuple[str, str, str, tuple[str, ...], str],
            tuple[
                tuple[dict[str, Any], ...],
                tuple[AclBlockedRecord, ...],
                tuple[AclBlockedStepRecord, ...],
                tuple[str, ...],
            ],
        ] = {}
        self._hits = 0
        self._misses = 0
        self._invalidations = 0
        self.reconfigure(acl_policy=acl_policy, config_hash=config_hash)

    @property
    def config_hash(self) -> str:
        """Return currently bound policy configuration hash."""
        return self._config_hash

    def reconfigure(self, acl_policy: dict[str, Any], config_hash: str) -> None:
        """Load and validate ACL levels, role ceilings, and priority-sorted rules."""
        if not isinstance(acl_policy, dict):
            raise AclPolicyError("acl_policy must be a dictionary")
        levels_raw = acl_policy.get("classification_levels")
        roles_raw = acl_policy.get("roles")
        rules_raw = acl_policy.get("rules", [])
        if not isinstance(levels_raw, dict) or not levels_raw:
            raise AclPolicyError("acl_policy.classification_levels must be a non-empty mapping")
        if not isinstance(roles_raw, dict) or not roles_raw:
            raise AclPolicyError("acl_policy.roles must be a non-empty mapping")
        if not isinstance(rules_raw, list):
            raise AclPolicyError("acl_policy.rules must be a list")

        levels: dict[str, int] = {}
        for key, val in levels_raw.items():
            levels[str(key)] = int(val)

        roles: dict[str, dict[str, Any]] = {}
        for role_name, cfg in roles_raw.items():
            if not isinstance(cfg, dict):
                raise AclPolicyError(f"Role config for {role_name} must be a dict")
            max_cls = str(cfg.get("max_classification") or "")
            if max_cls not in levels:
                raise AclPolicyError(f"Role {role_name} references unknown classification {max_cls}")
            zones = tuple(str(z) for z in cfg.get("allowed_zones", []))
            roles[str(role_name)] = {"max_classification": max_cls, "allowed_zones": zones}

        parsed_rules: list[AclRule] = []
        for idx, raw in enumerate(rules_raw):
            if not isinstance(raw, dict):
                raise AclPolicyError(f"ACL rule at index {idx} must be an object")
            effect = str(raw.get("effect") or "").lower().strip()
            if effect not in {"allow", "deny"}:
                raise AclPolicyError(f"ACL rule {raw.get('rule_id', idx)} has invalid effect: {effect}")
            rule_id = str(raw.get("rule_id") or f"RULE_{idx}").strip()
            parsed_rules.append(
                AclRule(
                    rule_id=rule_id,
                    priority=int(raw.get("priority", 0)),
                    effect=effect,
                    roles=tuple(str(r) for r in raw.get("roles", [])),
                    classifications=tuple(str(c) for c in raw.get("classifications", [])),
                    zones=tuple(str(z) for z in raw.get("zones", ["*"])),
                    reason=str(raw.get("reason") or f"Matched rule {rule_id}"),
                )
            )

        # Deterministic sort makes rule arbitration completely independent of input list order.
        parsed_rules.sort(key=lambda item: item.sort_key())

        self._levels = levels
        self._roles = roles
        self._rules = tuple(parsed_rules)
        if self._config_hash and self._config_hash != config_hash:
            self._invalidations += 1
        self._config_hash = config_hash
        self._cache.clear()

    def invalidate_cache(self, new_config_hash: str | None = None, acl_policy: dict[str, Any] | None = None) -> None:
        """Invalidate cached ACL decisions upon policy/edition change."""
        if acl_policy is not None and new_config_hash is not None:
            self.reconfigure(acl_policy=acl_policy, config_hash=new_config_hash)
            return
        self._cache.clear()
        self._invalidations += 1
        if new_config_hash:
            self._config_hash = new_config_hash

    def cache_stats(self) -> dict[str, Any]:
        """Return cache metrics and current bound config_hash."""
        return {
            "config_hash": self._config_hash,
            "entries": len(self._cache),
            "hits": self._hits,
            "misses": self._misses,
            "invalidations": self._invalidations,
        }

    @staticmethod
    def _corpus_fingerprint(documents: Sequence[dict[str, Any]]) -> str:
        """Hash document IDs, classifications, zones, and step scopes to key ACL cache safely."""
        pairs = []
        for d in documents:
            step_scopes = [
                (
                    str(s.get("step_id", "")),
                    str(s.get("classification", d.get("classification", ""))),
                )
                for s in d.get("maintenance_steps", [])
                if isinstance(s, dict)
            ]
            pairs.append(
                (
                    str(d.get("doc_id", "")),
                    str(d.get("classification", "")),
                    str(d.get("zone", "")),
                    step_scopes,
                )
            )
        raw = json.dumps(pairs, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _evaluate_document(
        self,
        ctx: WorkshopAccessContext,
        doc: dict[str, Any],
    ) -> tuple[bool, str, str]:
        """Evaluate whether a single document is permitted using order-independent priority rules."""
        role_cfg = self._roles.get(ctx.user_role)
        doc_cls = str(doc.get("classification") or "").strip()
        doc_zone = str(doc.get("zone") or "").strip()

        if role_cfg is None:
            return False, "UNKNOWN_ROLE", f"未登记的车间岗位角色: {ctx.user_role}"
        if doc_cls not in self._levels:
            return False, "UNKNOWN_CLASSIFICATION", f"文档密级未在策略矩阵内: {doc_cls}"

        role_zones = role_cfg["allowed_zones"]
        if "*" not in role_zones and ctx.workshop_zone not in role_zones:
            return (
                False,
                "ZONE_OUT_OF_SCOPE",
                f"角色 {ctx.user_role} 未授权在作业区 {ctx.workshop_zone} 检索工艺规程",
            )

        # Vault-issued special clearance is strictly scoped to (operator, zone, classification)
        # and overrides even high-priority deny rules; request payloads cannot reach this path.
        if doc_cls in ctx.trusted_clearance_overrides and (
            not doc_zone or "*" in role_zones or doc_zone == ctx.workshop_zone or doc_zone in role_zones
        ):
            return (
                True,
                SPECIAL_GRANT_RULE_ID,
                f"特批放行：{ctx.operator_id} 在 {ctx.workshop_zone} 获得 {doc_cls} 限时授权",
            )

        # Evaluate sorted rules first so explicit high-priority deny/allow decides deterministically.
        for rule in self._rules:
            if rule.matches(ctx.user_role, doc_cls, ctx.workshop_zone):
                if rule.effect == "deny":
                    return False, rule.rule_id, rule.reason
                if doc_zone and "*" not in role_zones and doc_zone not in role_zones:
                    return (
                        False,
                        "DOC_ZONE_RESTRICTED",
                        f"文档所属作业区 {doc_zone} 超出岗位 {ctx.user_role} 作业范围",
                    )
                if self._levels[doc_cls] > self._levels[role_cfg["max_classification"]]:
                    return (
                        False,
                        "CLASSIFICATION_CEILING_EXCEEDED",
                        f"文档密级 {doc_cls} 高于岗位上限 {role_cfg['max_classification']}",
                    )
                return True, rule.rule_id, rule.reason

        # Default ceiling fallback if no explicit rule matched.
        if self._levels[doc_cls] <= self._levels[role_cfg["max_classification"]] and (
            not doc_zone or "*" in role_zones or doc_zone in role_zones
        ):
            return True, "DEFAULT_ROLE_CEILING", "符合岗位密级与作业区基线"

        return (
            False,
            "DEFAULT_DENY",
            f"默认拒绝：角色 {ctx.user_role} 无权访问密级 {doc_cls}",
        )

    def _evaluate_step(
        self,
        ctx: WorkshopAccessContext,
        doc: dict[str, Any],
        step: dict[str, Any],
    ) -> tuple[bool, str, str]:
        """Evaluate a single maintenance step, falling back to the owning document classification."""
        step_cls = str(step.get("classification") or doc.get("classification") or "").strip()
        step_as_doc = dict(doc)
        step_as_doc["classification"] = step_cls
        return self._evaluate_document(ctx, step_as_doc)

    def _prune_document_steps(
        self,
        ctx: WorkshopAccessContext,
        doc: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, list[AclBlockedStepRecord]]:
        """Physically strip unauthorized maintenance steps before retrieval can score them."""
        raw_steps = doc.get("maintenance_steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            return dict(doc), []

        kept_steps: list[dict[str, Any]] = []
        blocked_steps: list[AclBlockedStepRecord] = []
        for step in raw_steps:
            if not isinstance(step, dict):
                continue
            step_id = str(step.get("step_id") or "")
            step_cls = str(step.get("classification") or doc.get("classification") or "").strip()
            allowed, rule_id, reason = self._evaluate_step(ctx, doc, step)
            if allowed:
                kept_steps.append(dict(step))
            else:
                blocked_steps.append(
                    AclBlockedStepRecord(
                        doc_id=str(doc.get("doc_id") or ""),
                        step_id=step_id,
                        classification=step_cls,
                        doc_zone=str(doc.get("zone") or ""),
                        matched_rule_id=rule_id,
                        reason=reason,
                    )
                )

        if not kept_steps:
            # Every step is out of scope: the document yields nothing executable for this operator.
            return None, blocked_steps

        sanitized = dict(doc)
        sanitized["maintenance_steps"] = kept_steps
        return sanitized, blocked_steps

    def cache_fingerprint(
        self,
        context: WorkshopAccessContext,
        documents: Sequence[dict[str, Any]],
    ) -> tuple[str, str, str, tuple[str, ...], str]:
        """Expose the compact O(n)-fingerprint cache key components used by hot-path callers."""
        ctx = context.normalized()
        return (
            self._config_hash,
            ctx.user_role,
            ctx.workshop_zone,
            ctx.trusted_clearance_overrides,
            self._corpus_fingerprint(documents),
        )

    def prune(
        self,
        context: WorkshopAccessContext,
        documents: Sequence[dict[str, Any]],
    ) -> AclPruneResult:
        """Hard-prune unauthorized documents and confidential steps before any retrieval scoring runs."""
        ctx = context.normalized()
        cache_key = self.cache_fingerprint(ctx, documents)
        fingerprint = json.dumps(list(cache_key), sort_keys=True, separators=(",", ":"))

        cached = self._cache.get(cache_key)
        if cached is not None:
            self._hits += 1
            permitted, blocked, blocked_steps, applied = cached
            return AclPruneResult(
                config_hash=self._config_hash,
                user_role=ctx.user_role,
                workshop_zone=ctx.workshop_zone,
                permitted_docs=permitted,
                blocked_records=blocked,
                blocked_steps=blocked_steps,
                applied_clearance_overrides=applied,
                cache_hit=True,
                cache_fingerprint=fingerprint,
            )

        self._misses += 1
        permitted_list: list[dict[str, Any]] = []
        blocked_list: list[AclBlockedRecord] = []
        blocked_step_list: list[AclBlockedStepRecord] = []

        for doc in documents:
            allowed, rule_id, reason = self._evaluate_document(ctx, doc)
            if not allowed:
                blocked_list.append(
                    AclBlockedRecord(
                        doc_id=str(doc.get("doc_id") or ""),
                        classification=str(doc.get("classification") or ""),
                        doc_zone=str(doc.get("zone") or ""),
                        matched_rule_id=rule_id,
                        reason=reason,
                    )
                )
                continue

            sanitized_doc, blocked_steps = self._prune_document_steps(ctx, doc)
            blocked_step_list.extend(blocked_steps)
            if sanitized_doc is None:
                blocked_list.append(
                    AclBlockedRecord(
                        doc_id=str(doc.get("doc_id") or ""),
                        classification=str(doc.get("classification") or ""),
                        doc_zone=str(doc.get("zone") or ""),
                        matched_rule_id="ALL_STEPS_BLOCKED",
                        reason="文档全部检修步骤均超出岗位密级，无公开步骤可签发",
                    )
                )
                continue
            permitted_list.append(sanitized_doc)

        permitted_tuple = tuple(permitted_list)
        blocked_tuple = tuple(blocked_list)
        blocked_step_tuple = tuple(blocked_step_list)
        applied_tuple = tuple(ctx.trusted_clearance_overrides)
        self._cache[cache_key] = (permitted_tuple, blocked_tuple, blocked_step_tuple, applied_tuple)

        return AclPruneResult(
            config_hash=self._config_hash,
            user_role=ctx.user_role,
            workshop_zone=ctx.workshop_zone,
            permitted_docs=permitted_tuple,
            blocked_records=blocked_tuple,
            blocked_steps=blocked_step_tuple,
            applied_clearance_overrides=applied_tuple,
            cache_hit=False,
            cache_fingerprint=fingerprint,
        )
