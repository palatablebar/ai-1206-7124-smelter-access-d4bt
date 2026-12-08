"""Furnace checklist grounding verifier with shifted Softmax and Helmholtz free-energy gate."""

from __future__ import annotations

import math
import re
from typing import Any, Sequence

from .contracts import (
    GroundedSentence,
    GroundingError,
    GroundingReport,
    SoftmaxCalibration,
)

_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_CITE_RE = re.compile(r"\[([A-Za-z0-9_-]+)\]")
_SENT_SPLIT_RE = re.compile(r"[。；;\n]+")
_DOMAIN_PHRASES: tuple[str, ...] = (
    "冰铜品位",
    "氧料比",
    "硅铁比",
    "反应塔",
    "沉淀池",
    "上升烟道",
    "闪速炉",
    "精矿喷嘴",
    "分配风",
    "富氧浓度",
    "磁铁矿",
    "保密配料",
    "熔剂系数",
    "石灰石",
    "含水率",
    "蒸汽干燥机",
    "定量给料机",
    "挂牌上锁",
    "能量隔离",
    "放渣口",
    "渣含铜",
    "泡沫层",
    "高砷高铋",
    "铜精矿",
    "氧枪调节阀",
    "一氧化碳",
    "二氧化硫",
)


class FurnaceGroundCheckService:
    """Verify furnace control checklists sentence-by-sentence and refuse low-evidence queries."""

    def __init__(
        self,
        temperature: float = 1.25,
        free_energy_threshold: float = -2.15,
        min_confidence: float = 0.28,
        min_grounding_ratio: float = 0.65,
    ) -> None:
        if temperature <= 0.0:
            raise GroundingError("temperature must be strictly positive")
        if not (0.0 <= min_confidence <= 1.0):
            raise GroundingError("min_confidence must be in [0, 1]")
        if not (0.0 <= min_grounding_ratio <= 1.0):
            raise GroundingError("min_grounding_ratio must be in [0, 1]")
        self.temperature = float(temperature)
        self.free_energy_threshold = float(free_energy_threshold)
        self.min_confidence = float(min_confidence)
        self.min_grounding_ratio = float(min_grounding_ratio)

    @staticmethod
    def calibrate_logits(logits: Sequence[float], temperature: float) -> SoftmaxCalibration:
        """Compute shifted LogSumExp, temperature-scaled Softmax, and Helmholtz free energy."""
        if temperature <= 0.0:
            raise GroundingError("temperature must be strictly positive")
        if not logits:
            return SoftmaxCalibration(
                temperature=temperature,
                logits=(),
                probabilities=(),
                log_sum_exp=0.0,
                free_energy=0.0,
                top_confidence=0.0,
            )

        scaled = [float(z) / temperature for z in logits]
        shift = max(scaled)
        exps = [math.exp(val - shift) for val in scaled]
        sum_exp = sum(exps)
        lse = shift + math.log(sum_exp)
        probs = tuple(val / sum_exp for val in exps)
        free_energy = -temperature * lse
        return SoftmaxCalibration(
            temperature=temperature,
            logits=tuple(float(z) for z in logits),
            probabilities=probs,
            log_sum_exp=lse,
            free_energy=free_energy,
            top_confidence=max(probs),
        )

    @staticmethod
    def _extract_feature_tokens(text: str) -> set[str]:
        """Extract domain phrases, ASCII tokens, and CJK bigrams for lexical overlap checks."""
        lowered = text.lower()
        feats: set[str] = set()
        for phrase in _DOMAIN_PHRASES:
            if phrase in lowered:
                feats.add(phrase)
        for token in re.findall(r"[a-z0-9]+(?:[.#/_-][a-z0-9]+)*", lowered):
            feats.add(token)
        cjk_chars = [ch for ch in lowered if "\u4e00" <= ch <= "\u9fff"]
        for i in range(len(cjk_chars) - 1):
            feats.add(cjk_chars[i] + cjk_chars[i + 1])
        return feats

    @staticmethod
    def _clause_numbers(clause: dict[str, Any]) -> set[float]:
        """Collect all numeric values declared in clause title, content, and structured parameters."""
        nums: set[float] = set()
        combined = f"{clause.get('title') or ''} {clause.get('content') or ''}"
        for match in _NUM_RE.findall(combined):
            nums.add(float(match))
        for val in (clause.get("parameters") or {}).values():
            if isinstance(val, (int, float)):
                nums.add(float(val))
        return nums

    def build_grounded_checklist(
        self,
        query_terms: Sequence[str],
        ranked_clauses: Sequence[dict[str, Any]],
        max_clauses: int = 2,
    ) -> str:
        """Synthesize a cited furnace control checklist strictly from permitted active clauses."""
        if not ranked_clauses:
            return ""
        sentences: list[str] = []
        for clause in ranked_clauses[:max_clauses]:
            doc_id = str(clause.get("doc_id") or "")
            title = str(clause.get("title") or "")
            content = str(clause.get("content") or "").strip()
            first_clause_sent = _SENT_SPLIT_RE.split(content)[0].strip()
            if first_clause_sent:
                sentences.append(f"依据 [{doc_id}]（{title}）：{first_clause_sent}。")
        if query_terms and sentences:
            return "\n".join(sentences)
        return "\n".join(sentences)

    def _evidence_logits(
        self,
        query_terms: Sequence[str],
        ranked_clauses: Sequence[dict[str, Any]],
    ) -> list[float]:
        """Compute calibrated evidence logits combining query term coverage and dual-path rank scores."""
        q_feats = self._extract_feature_tokens(" ".join(query_terms))
        logits: list[float] = []
        for clause in ranked_clauses:
            doc_text = f"{clause.get('title', '')} {clause.get('content', '')}"
            d_feats = self._extract_feature_tokens(doc_text)
            overlap = len(q_feats & d_feats) / max(1, len(q_feats)) if q_feats else 0.0
            bm25 = float(clause.get("bm25_score", 0.0))
            vec = float(clause.get("vector_score", 0.0))
            raw_logit = 1.6 * overlap + 0.35 * math.log1p(max(0.0, bm25)) + 1.8 * max(0.0, vec)
            logits.append(raw_logit)
        return logits

    def verify_checklist(
        self,
        query_terms: Sequence[str],
        permitted_clauses: Sequence[dict[str, Any]],
        candidate_checklist: str | None = None,
        explicit_logits: Sequence[float] | None = None,
        acl_blocked_all: bool = False,
    ) -> GroundingReport:
        """Verify checklist sentences against permitted clauses and enforce free-energy refusal."""
        if acl_blocked_all or not permitted_clauses:
            empty_cal = self.calibrate_logits(explicit_logits or (), self.temperature)
            reason = (
                "车间工艺密级前置过滤后无可用授权规程，拒绝回答越权或无权问题"
                if acl_blocked_all
                else "当前无有效且未作废的闪速炉规程条文支持该查询"
            )
            return GroundingReport(
                decision="REFUSE",
                refusal_reason=reason,
                checklist_sentences=(),
                cited_doc_ids=(),
                grounding_ratio=0.0,
                calibration=empty_cal,
                checklist_text="",
            )

        logits = list(explicit_logits) if explicit_logits is not None else self._evidence_logits(query_terms, permitted_clauses)
        calibration = self.calibrate_logits(logits, self.temperature)

        checklist_text = (
            candidate_checklist.strip()
            if candidate_checklist is not None
            else self.build_grounded_checklist(query_terms, permitted_clauses)
        )
        raw_sentences = [s.strip() for s in _SENT_SPLIT_RE.split(checklist_text) if s.strip()]

        clause_map = {str(c.get("doc_id") or ""): c for c in permitted_clauses}
        clause_feats = {
            did: self._extract_feature_tokens(f"{c.get('title', '')} {c.get('content', '')}")
            for did, c in clause_map.items()
        }
        clause_nums = {did: self._clause_numbers(c) for did, c in clause_map.items()}

        verified_sentences: list[GroundedSentence] = []
        all_cited: list[str] = []

        for idx, sent in enumerate(raw_sentences):
            cites = tuple(_CITE_RE.findall(sent))
            sent_body = _CITE_RE.sub(" ", sent)
            nums = tuple(_NUM_RE.findall(sent_body))
            sent_feats = self._extract_feature_tokens(sent_body)

            if not cites:
                verified_sentences.append(
                    GroundedSentence(
                        sentence_index=idx,
                        text=sent,
                        cited_doc_ids=(),
                        numeric_tokens=nums,
                        lexical_overlap=0.0,
                        numeric_verified=False,
                        is_grounded=False,
                        failure_reason="缺少 [doc_id] 引用出处",
                    )
                )
                continue

            unknown_cites = [cid for cid in cites if cid not in clause_map]
            if unknown_cites:
                verified_sentences.append(
                    GroundedSentence(
                        sentence_index=idx,
                        text=sent,
                        cited_doc_ids=cites,
                        numeric_tokens=nums,
                        lexical_overlap=0.0,
                        numeric_verified=False,
                        is_grounded=False,
                        failure_reason=f"引用了未授权或已作废文档: {', '.join(unknown_cites)}",
                    )
                )
                continue

            union_feats: set[str] = set()
            union_nums: set[float] = set()
            for cid in cites:
                union_feats.update(clause_feats[cid])
                union_nums.update(clause_nums[cid])
                if cid not in all_cited:
                    all_cited.append(cid)

            overlap = len(sent_feats & union_feats) / max(1, len(sent_feats)) if sent_feats else 0.0
            numeric_ok = True
            for n_str in nums:
                n_val = float(n_str)
                if not any(abs(n_val - ref) <= 1e-4 for ref in union_nums):
                    numeric_ok = False
                    break

            is_grounded = numeric_ok and overlap >= 0.35
            fail_reason = None
            if not numeric_ok:
                fail_reason = "句子中的工艺参数数值与引用条文不一致"
            elif overlap < 0.35:
                fail_reason = f"句子词法溯源重合度不足 ({overlap:.2f} < 0.35)"

            verified_sentences.append(
                GroundedSentence(
                    sentence_index=idx,
                    text=sent,
                    cited_doc_ids=cites,
                    numeric_tokens=nums,
                    lexical_overlap=overlap,
                    numeric_verified=numeric_ok,
                    is_grounded=is_grounded,
                    failure_reason=fail_reason,
                )
            )

        grounded_cnt = sum(1 for item in verified_sentences if item.is_grounded)
        grounding_ratio = grounded_cnt / max(1, len(verified_sentences)) if verified_sentences else 0.0

        refusal_reasons: list[str] = []
        if calibration.free_energy > self.free_energy_threshold:
            refusal_reasons.append(
                f"自由能 {calibration.free_energy:.4f} 高于门限 {self.free_energy_threshold:.4f}（检索证据不足或属于域外问题）"
            )
        if calibration.top_confidence < self.min_confidence:
            refusal_reasons.append(
                f"校准最高置信度 {calibration.top_confidence:.4f} 低于门限 {self.min_confidence:.4f}"
            )
        if grounding_ratio < self.min_grounding_ratio:
            refusal_reasons.append(
                f"核对单逐句溯源通过率 {grounding_ratio:.2f} 低于门限 {self.min_grounding_ratio:.2f}"
            )

        if refusal_reasons:
            return GroundingReport(
                decision="REFUSE",
                refusal_reason="；".join(refusal_reasons),
                checklist_sentences=tuple(verified_sentences),
                cited_doc_ids=tuple(all_cited),
                grounding_ratio=grounding_ratio,
                calibration=calibration,
                checklist_text="",
            )

        return GroundingReport(
            decision="APPROVE",
            refusal_reason=None,
            checklist_sentences=tuple(verified_sentences),
            cited_doc_ids=tuple(all_cited),
            grounding_ratio=grounding_ratio,
            calibration=calibration,
            checklist_text=checklist_text,
        )
