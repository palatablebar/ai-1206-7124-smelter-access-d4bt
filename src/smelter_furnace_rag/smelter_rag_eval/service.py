"""Offline RAG evaluation service for Recall@k, MRR, faithfulness, and empty-set buckets."""

from __future__ import annotations

from typing import Any, Sequence

from .contracts import (
    CaseEvalOutcome,
    EvalCaseInput,
    EvalError,
    EvalSummary,
)


class SmelterRagEvalService:
    """Evaluate smelter RAG quality while distinguishing empty relevant sets from ACL blocks."""

    def __init__(self, default_k: int = 3) -> None:
        if default_k <= 0:
            raise EvalError("default_k must be positive")
        self.default_k = int(default_k)

    @staticmethod
    def parse_case(raw: dict[str, Any], index: int = 0) -> EvalCaseInput:
        """Validate and parse a raw JSON evaluation case into EvalCaseInput."""
        if not isinstance(raw, dict):
            raise EvalError(f"Evaluation case at index {index} must be an object")
        case_id = str(raw.get("case_id") or f"EVAL-{index:03d}").strip()
        rel_ids = tuple(str(x) for x in raw.get("relevant_doc_ids", []))
        ret_ids = tuple(str(x) for x in raw.get("retrieved_doc_ids", []))
        cited_ids = tuple(str(x) for x in raw.get("cited_doc_ids", []))
        forbidden = tuple(str(x) for x in raw.get("revoked_or_blocked_doc_ids", []))
        pool_size = int(raw.get("permitted_pool_size", len(ret_ids)))
        if pool_size < 0:
            raise EvalError(f"Case {case_id} permitted_pool_size cannot be negative")
        grounding_ratio = float(raw.get("grounding_ratio", 1.0 if cited_ids else 0.0))
        decision = str(raw.get("decision") or ("REFUSE" if not ret_ids else "APPROVE")).upper()
        expected = str(raw.get("expected_decision") or ("REFUSE" if not rel_ids or pool_size == 0 else "APPROVE")).upper()
        return EvalCaseInput(
            case_id=case_id,
            relevant_doc_ids=rel_ids,
            retrieved_doc_ids=ret_ids,
            permitted_pool_size=pool_size,
            decision=decision,
            cited_doc_ids=cited_ids,
            grounding_ratio=max(0.0, min(1.0, grounding_ratio)),
            expected_decision=expected,
            revoked_or_blocked_doc_ids=forbidden,
        )

    def evaluate_case(self, case: EvalCaseInput, k: int) -> CaseEvalOutcome:
        """Evaluate a single case and assign it to STANDARD, EMPTY_RELEVANT_SET, or ACL_EMPTY_POOL."""
        forbidden_set = set(case.revoked_or_blocked_doc_ids)
        leaked = tuple(sorted(cid for cid in case.cited_doc_ids if cid in forbidden_set))
        decision_matched = case.decision == case.expected_decision

        # Explicit bucket classification prevents conflating ACL blocks with OOD or retrieval misses.
        if case.permitted_pool_size == 0:
            faithfulness = 1.0 if (case.decision == "REFUSE" and not case.cited_doc_ids and not leaked) else 0.0
            return CaseEvalOutcome(
                case_id=case.case_id,
                bucket_type="ACL_EMPTY_POOL",
                recall_at_k=None,
                reciprocal_rank=None,
                faithfulness=faithfulness,
                leaked_forbidden_cites=leaked,
                decision_matched=decision_matched,
            )

        if not case.relevant_doc_ids:
            faithfulness = 1.0 if (case.decision == "REFUSE" and not leaked) else 0.0
            return CaseEvalOutcome(
                case_id=case.case_id,
                bucket_type="EMPTY_RELEVANT_SET",
                recall_at_k=None,
                reciprocal_rank=None,
                faithfulness=faithfulness,
                leaked_forbidden_cites=leaked,
                decision_matched=decision_matched,
            )

        top_k_ids = case.retrieved_doc_ids[:k]
        rel_set = set(case.relevant_doc_ids)
        hits = sum(1 for did in top_k_ids if did in rel_set)
        recall = hits / len(rel_set)

        rr = 0.0
        for rank, did in enumerate(case.retrieved_doc_ids, start=1):
            if did in rel_set:
                rr = 1.0 / rank
                break

        faithfulness = 0.0 if leaked else case.grounding_ratio
        return CaseEvalOutcome(
            case_id=case.case_id,
            bucket_type="STANDARD",
            recall_at_k=recall,
            reciprocal_rank=rr,
            faithfulness=faithfulness,
            leaked_forbidden_cites=leaked,
            decision_matched=decision_matched,
        )

    def evaluate(
        self,
        cases: Sequence[EvalCaseInput | dict[str, Any]],
        k: int | None = None,
    ) -> EvalSummary:
        """Aggregate Recall@k, MRR, citation faithfulness, and empty-pool/empty-relevant accuracy."""
        cutoff = self.default_k if k is None else int(k)
        if cutoff <= 0:
            raise EvalError("Cutoff k must be positive")

        parsed = [
            item if isinstance(item, EvalCaseInput) else self.parse_case(item, idx)
            for idx, item in enumerate(cases)
        ]

        if not parsed:
            return EvalSummary(
                k=cutoff,
                total_cases=0,
                standard_cases=0,
                empty_relevant_cases=0,
                acl_empty_pool_cases=0,
                mean_recall_at_k=None,
                mean_mrr=None,
                mean_citation_faithfulness=0.0,
                ood_refusal_accuracy=None,
                acl_block_accuracy=None,
                zero_leakage_rate=1.0,
                case_outcomes=(),
            )

        outcomes = tuple(self.evaluate_case(case, cutoff) for case in parsed)
        std_items = [o for o in outcomes if o.bucket_type == "STANDARD"]
        empty_rel_items = [o for o in outcomes if o.bucket_type == "EMPTY_RELEVANT_SET"]
        acl_empty_items = [o for o in outcomes if o.bucket_type == "ACL_EMPTY_POOL"]

        mean_recall = (
            sum(o.recall_at_k for o in std_items if o.recall_at_k is not None) / len(std_items)
            if std_items
            else None
        )
        mean_mrr = (
            sum(o.reciprocal_rank for o in std_items if o.reciprocal_rank is not None) / len(std_items)
            if std_items
            else None
        )
        mean_faith = sum(o.faithfulness for o in outcomes) / len(outcomes)
        ood_acc = (
            sum(1 for o in empty_rel_items if o.decision_matched) / len(empty_rel_items)
            if empty_rel_items
            else None
        )
        acl_acc = (
            sum(1 for o in acl_empty_items if o.decision_matched) / len(acl_empty_items)
            if acl_empty_items
            else None
        )
        zero_leak_rate = sum(1 for o in outcomes if not o.leaked_forbidden_cites) / len(outcomes)

        return EvalSummary(
            k=cutoff,
            total_cases=len(outcomes),
            standard_cases=len(std_items),
            empty_relevant_cases=len(empty_rel_items),
            acl_empty_pool_cases=len(acl_empty_items),
            mean_recall_at_k=mean_recall,
            mean_mrr=mean_mrr,
            mean_citation_faithfulness=mean_faith,
            ood_refusal_accuracy=ood_acc,
            acl_block_accuracy=acl_acc,
            zero_leakage_rate=zero_leak_rate,
            case_outcomes=outcomes,
        )
