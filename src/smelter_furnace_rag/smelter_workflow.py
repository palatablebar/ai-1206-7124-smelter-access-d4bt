"""End-to-end workflow orchestrator connecting M1..M8 for copper flash smelter RAG."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Sequence

from smelter_furnace_rag.charge_cite_ledger import ChargeCiteLedgerService
from smelter_furnace_rag.flash_rev_resolver import FlashRevResolverService
from smelter_furnace_rag.furnace_ground_check import FurnaceGroundCheckService
from smelter_furnace_rag.matte_dialog_lexer import MatteDialogLexerService
from smelter_furnace_rag.slag_clause_fuser import BatchQueryItem, SlagClauseFuserService
from smelter_furnace_rag.smelter_edition_vault import SmelterEditionVaultService
from smelter_furnace_rag.smelter_rag_eval import SmelterRagEvalService
from smelter_furnace_rag.smelter_wal_db import (
    SmelterWalDatabase,
    default_db_path,
    default_policy_path,
    default_seed_path,
    load_json_file,
    project_root,
)
from smelter_furnace_rag.workshop_acl_pruner import (
    WorkshopAccessContext,
    WorkshopAclPrunerService,
)


class SmelterWorkflow:
    """Coordinate multi-turn lexing, ACL pruning, revision DAG resolution, RRF fusion, grounding, and ledgering."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        policy_path: Path | str | None = None,
        seed_path: Path | str | None = None,
    ) -> None:
        resolved_db = Path(db_path) if db_path else default_db_path()
        resolved_policy = Path(policy_path) if policy_path else default_policy_path()
        resolved_seed = Path(seed_path) if seed_path else default_seed_path()

        self.db = SmelterWalDatabase(resolved_db)
        initial_policy = load_json_file(resolved_policy)
        initial_corpus = load_json_file(resolved_seed)

        self.vault_service = SmelterEditionVaultService(
            db=self.db,
            initial_policy=initial_policy,
            initial_corpus=initial_corpus,
        )
        state = self.vault_service.get_state()

        self.lexer_service = MatteDialogLexerService()
        self.acl_service = WorkshopAclPrunerService(
            acl_policy=state.policy["acl"],
            config_hash=state.config_hash,
        )
        self.rev_service = FlashRevResolverService(config_hash=state.config_hash)
        self.ledger_service = ChargeCiteLedgerService(db=self.db, config_hash=state.config_hash)

        ret_cfg = state.policy.get("retrieval", {})
        self.fuser_service = SlagClauseFuserService(
            bm25_k1=float(ret_cfg.get("bm25_k1", 1.5)),
            bm25_b=float(ret_cfg.get("bm25_b", 0.75)),
            rrf_k=int(ret_cfg.get("rrf_k", 60)),
            bm25_weight=float(ret_cfg.get("bm25_weight", 1.0)),
            vector_weight=float(ret_cfg.get("vector_weight", 1.0)),
        )

        grd_cfg = state.policy.get("grounding", {})
        self.ground_service = FurnaceGroundCheckService(
            temperature=float(grd_cfg.get("temperature", 1.25)),
            free_energy_threshold=float(grd_cfg.get("free_energy_threshold", -2.15)),
            min_confidence=float(grd_cfg.get("min_confidence", 0.28)),
            min_grounding_ratio=float(grd_cfg.get("min_grounding_ratio", 0.65)),
        )
        self.eval_service = SmelterRagEvalService(default_k=int(ret_cfg.get("top_k", 5)))

        self.vault_service.bind_downstream(
            acl_pruner=self.acl_service,
            rev_resolver=self.rev_service,
            cite_ledger=self.ledger_service,
        )

    def ask_pipeline(
        self,
        dialog: str | Sequence[dict[str, Any] | str],
        user_role: str = "smelter_control",
        workshop_zone: str = "zone_flash_furnace",
        operator_id: str = "foreman_shift_a",
        query_utc: str | None = None,
        top_k: int | None = None,
        candidate_checklist: str | None = None,
        documents_override: Sequence[dict[str, Any]] | None = None,
        record_ledger: bool = True,
    ) -> dict[str, Any]:
        """Execute full RAG pipeline: lex -> ACL prune -> revision DAG -> RRF -> ground -> ledger."""
        state = self.vault_service.get_state()
        corpus_docs = list(documents_override) if documents_override is not None else list(state.corpus.get("documents", []))
        effective_utc = query_utc or str(state.corpus.get("default_query_utc") or "2026-12-06T08:00:00Z")
        ret_top_k = int(top_k or state.policy.get("retrieval", {}).get("top_k", 5))

        lexed = self.lexer_service.lex_dialog(dialog)
        acl_ctx = WorkshopAccessContext(
            user_role=user_role,
            workshop_zone=workshop_zone,
            operator_id=operator_id,
        )
        acl_res = self.acl_service.prune(acl_ctx, corpus_docs)
        rev_res = self.rev_service.resolve(
            documents=acl_res.permitted_docs,
            query_utc=effective_utc,
            raise_on_cycle=False,
        )

        acl_blocked_all = len(acl_res.permitted_docs) == 0 and len(acl_res.blocked_records) > 0
        fusion_res = self.fuser_service.fuse(
            query_terms=lexed.normalized_terms(),
            documents=rev_res.active_docs,
            query_slots=lexed.slots.to_dict(),
            top_k=ret_top_k,
            query_id=f"ask_{operator_id}",
        )

        ranked_dicts = [hit.to_dict() for hit in fusion_res.hits]
        ground_res = self.ground_service.verify_checklist(
            query_terms=lexed.normalized_terms(),
            permitted_clauses=ranked_dicts,
            candidate_checklist=candidate_checklist,
            acl_blocked_all=acl_blocked_all,
        )

        if acl_blocked_all:
            event_type = "ACL_BLOCKED"
        elif ground_res.decision == "REFUSE":
            event_type = "REFUSAL_ISSUED"
        else:
            event_type = "CHECKLIST_ISSUED"

        ledger_entry = None
        if record_ledger:
            ledger_entry = self.ledger_service.record_event(
                event_type=event_type,
                user_role=user_role,
                workshop_zone=workshop_zone,
                decision=ground_res.decision,
                config_hash=state.config_hash,
                payload={
                    "operator_id": operator_id,
                    "query_utc": effective_utc,
                    "clean_query": lexed.clean_combined,
                    "cited_doc_ids": list(ground_res.cited_doc_ids),
                    "blocked_acl_doc_ids": [rec.doc_id for rec in acl_res.blocked_records],
                    "blocked_rev_doc_ids": [rec.doc_id for rec in rev_res.blocked_revisions],
                    "grounding_ratio": ground_res.grounding_ratio,
                    "free_energy": ground_res.calibration.free_energy,
                    "refusal_reason": ground_res.refusal_reason,
                },
            )

        return {
            "active_version": state.active_version,
            "config_hash": state.config_hash,
            "query_utc": effective_utc,
            "lexer": lexed.to_dict(),
            "acl_prune": acl_res.to_dict(),
            "revision_resolve": rev_res.to_dict(),
            "fusion": fusion_res.to_dict(),
            "grounding": ground_res.to_dict(),
            "ledger_entry": ledger_entry.to_dict() if ledger_entry else None,
        }

    def run_demo(self) -> dict[str, Any]:
        """Run standard multi-turn flash smelter foreman inquiry and verify ledger chain."""
        turns = [
            {"speaker": "foreman", "text": "1#闪速炉当前反应塔运行正常，准备微调工艺参数。"},
            {"speaker": "foreman", "text": "冰铜品位目标65.0%，氧料比188 Nm3/t与硅铁比0.85该怎么核对？"},
        ]
        ask_out = self.ask_pipeline(
            dialog=turns,
            user_role="smelter_control",
            workshop_zone="zone_flash_furnace",
            operator_id="duty_foreman_li",
        )
        chain = self.ledger_service.verify_chain()
        return {
            "mode": "demo",
            "ask_result": ask_out,
            "ledger_chain": chain.to_dict(),
            "cache_stats": {
                "workshop_acl_pruner": self.acl_service.cache_stats(),
                "flash_rev_resolver": self.rev_service.cache_stats(),
                "charge_cite_ledger": self.ledger_service.cache_stats(),
            },
        }

    def run_degraded_scenarios(self) -> dict[str, Any]:
        """Run dirty lexer, unauthorized ACL, cycle/boundary revision, RRF scale, batch, and OOD checks."""
        sample_dir = project_root() / "sample_data"
        dirty_dialogs = load_json_file(sample_dir / "matte_dialogs_dirty.json").get("dialogs", [])
        dirty_revs = load_json_file(sample_dir / "flash_revisions_dirty.json").get("documents", [])

        dirty_case = dirty_dialogs[0] if dirty_dialogs else {
            "turns": [{"speaker": "foreman", "text": "\ufeff\u200b１＃闪速炉\u200c冰铜品位６５．０％，氧料比１８８"}]
        }
        lexed = self.lexer_service.lex_dialog(dirty_case["turns"])
        raw_bytes = lexed.raw_combined.encode("utf-8")
        offsets_verified = all(
            lexed.raw_combined[t.char_start : t.char_end] == t.raw_slice
            and raw_bytes[t.byte_start : t.byte_end].decode("utf-8") == t.raw_slice
            for t in lexed.tokens
        )

        # Unauthorized contractor asking for secret batching parameters.
        acl_blocked_res = self.ask_pipeline(
            dialog="请调出高砷高铋精矿保密配料与石灰石熔剂系数。",
            user_role="external_contractor",
            workshop_zone="zone_maintenance_bay",
            operator_id="ext_welder_02",
        )

        # Revision DAG with cycle + boundary expiration at exact effective_end.
        rev_cycle_res = self.rev_service.resolve(
            documents=dirty_revs,
            query_utc="2026-06-01T00:00:00Z",
            raise_on_cycle=False,
        )

        # RRF scale invariance & batch invariance checks.
        state = self.vault_service.get_state()
        active_docs = self.rev_service.resolve(
            state.corpus["documents"],
            query_utc="2026-12-06T08:00:00Z",
        ).active_docs
        q_terms = ["冰铜品位", "氧料比", "硅铁比"]
        res_base = self.fuser_service.fuse(q_terms, active_docs)
        res_scaled = self.fuser_service.fuse(q_terms, active_docs, bm25_scale=1000.0, vector_scale=0.001)
        scale_invariant = [h.doc_id for h in res_base.hits] == [h.doc_id for h in res_scaled.hits]

        batch_out = self.fuser_service.fuse_batch(
            [
                BatchQueryItem("q1", ("冰铜品位", "氧料比", "硅铁比", "__PAD__", "__PAD__"), (True, True, True, False, False)),
                BatchQueryItem("q2", ("含水率", "__PAD__", "__PAD__", "__PAD__", "__PAD__"), (True, False, False, False, False)),
            ],
            active_docs,
        )
        batch_invariant = abs(batch_out[0].hits[0].rrf_score - res_base.hits[0].rrf_score) < 1e-12

        # Low-evidence / OOD query refusal.
        ood_res = self.ask_pipeline(
            dialog="钛白粉硫酸法回转窑煅烧带窑皮结圈怎么清理？",
            user_role="smelter_control",
            workshop_zone="zone_flash_furnace",
            operator_id="duty_foreman_ood",
        )

        # Evaluate mixed dataset including empty relevant set and ACL empty pool.
        eval_cases = load_json_file(sample_dir / "smelter_eval_cases.json").get("cases", [])
        eval_summary = self.eval_service.evaluate(eval_cases, k=3)

        # Deep-copy summary for clean verification.
        return {
            "mode": "degraded",
            "dirty_offsets_verified": offsets_verified,
            "stripped_cf_count": lexed.stripped_cf_count,
            "acl_blocked_decision": acl_blocked_res["grounding"]["decision"],
            "acl_blocked_count": acl_blocked_res["acl_prune"]["blocked_count"],
            "rev_detected_cycles": [list(c) for c in rev_cycle_res.detected_cycles],
            "rev_blocked_ids": [b.doc_id for b in rev_cycle_res.blocked_revisions],
            "rrf_scale_invariant": scale_invariant,
            "batch_invariant": batch_invariant,
            "ood_decision": ood_res["grounding"]["decision"],
            "ood_free_energy": ood_res["grounding"]["calibration"]["free_energy"],
            "eval_summary": copy.deepcopy(eval_summary.to_dict()),
        }
