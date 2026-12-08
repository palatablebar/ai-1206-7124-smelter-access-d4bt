"""Dual-path BM25 + process-parameter vector cosine retrieval with RRF rank fusion."""

from __future__ import annotations

from collections import Counter
import math
import re
from typing import Any, Sequence

from .contracts import (
    BatchQueryItem,
    FusedClauseHit,
    FusionError,
    FusionResult,
)

_DOC_TERMS: tuple[str, ...] = (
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
    "水套",
)
_ASCII_RE = re.compile(r"[a-z0-9]+(?:[.#/_-][a-z0-9]+)*%?")


class SlagClauseFuserService:
    """Fuse BM25 lexical retrieval and process-parameter cosine similarity via RRF."""

    def __init__(
        self,
        bm25_k1: float = 1.5,
        bm25_b: float = 0.75,
        rrf_k: int = 60,
        bm25_weight: float = 1.0,
        vector_weight: float = 1.0,
    ) -> None:
        if bm25_k1 < 0.0 or not (0.0 <= bm25_b <= 1.0):
            raise FusionError("Invalid BM25 hyperparameters")
        if rrf_k <= 0:
            raise FusionError("rrf_k must be positive")
        if bm25_weight < 0.0 or vector_weight < 0.0:
            raise FusionError("RRF weights must be non-negative")
        self.bm25_k1 = float(bm25_k1)
        self.bm25_b = float(bm25_b)
        self.rrf_k = int(rrf_k)
        self.bm25_weight = float(bm25_weight)
        self.vector_weight = float(vector_weight)

    @staticmethod
    def tokenize_document(doc: dict[str, Any]) -> list[str]:
        """Extract domain terms, ASCII tokens, and CJK bigrams from a SOP document."""
        text = " ".join(
            [
                str(doc.get("title") or ""),
                str(doc.get("clause_code") or ""),
                str(doc.get("furnace_unit") or ""),
                str(doc.get("content") or ""),
            ]
        ).lower()
        tokens: list[str] = []
        idx = 0
        length = len(text)
        sorted_terms = sorted(_DOC_TERMS, key=lambda t: (-len(t), t))
        while idx < length:
            ch = text[idx]
            if ch.isspace():
                idx += 1
                continue
            matched = next((t for t in sorted_terms if text.startswith(t, idx)), None)
            if matched is not None:
                tokens.append(matched)
                idx += len(matched)
                continue
            ascii_m = _ASCII_RE.match(text, idx)
            if ascii_m:
                tokens.append(ascii_m.group(0))
                idx = ascii_m.end()
                continue
            if "\u4e00" <= ch <= "\u9fff":
                if idx + 1 < length and "\u4e00" <= text[idx + 1] <= "\u9fff":
                    tokens.append(text[idx : idx + 2])
                else:
                    tokens.append(ch)
            idx += 1
        return tokens

    @staticmethod
    def _build_process_vector(
        terms: Sequence[str],
        slots: dict[str, Any],
    ) -> dict[str, float]:
        """Construct sparse domain + scaled physical parameter vector for cosine scoring."""
        vec: dict[str, float] = {}
        for term in terms:
            key = f"tok:{term.lower()}"
            vec[key] = vec.get(key, 0.0) + 1.0

        unit = str(slots.get("furnace_unit") or "").strip()
        if unit:
            vec[f"unit:{unit}"] = 2.0

        # Normalize physical furnace metrics into dimensionless coordinates.
        matte = slots.get("matte_grade_pct")
        if matte is not None:
            vec["param:matte"] = float(matte) / 70.0
        oxy = slots.get("oxygen_conc_ratio")
        if oxy is not None:
            vec["param:oxy"] = float(oxy) / 220.0
        slag = slots.get("slag_sio2_fe_ratio")
        if slag is not None:
            vec["param:slag"] = float(slag) / 1.2
        temp = slots.get("shaft_temp_c")
        if temp is not None:
            vec["param:temp"] = float(temp) / 1400.0
        return vec

    @staticmethod
    def _cosine_similarity(vec_a: dict[str, float], vec_b: dict[str, float]) -> float:
        """Compute exact cosine similarity over two sparse feature dictionaries."""
        if not vec_a or not vec_b:
            return 0.0
        dot = sum(val * vec_b.get(key, 0.0) for key, val in vec_a.items())
        norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
        norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return dot / (norm_a * norm_b)

    def fuse(
        self,
        query_terms: Sequence[str],
        documents: Sequence[dict[str, Any]],
        query_slots: dict[str, Any] | None = None,
        top_k: int = 5,
        query_id: str = "q_single",
        bm25_scale: float = 1.0,
        vector_scale: float = 1.0,
    ) -> FusionResult:
        """Rank permitted active documents using BM25 + process-vector cosine RRF."""
        if bm25_scale <= 0.0 or vector_scale <= 0.0:
            raise FusionError("Path scaling factors must be strictly positive")
        if top_k <= 0:
            raise FusionError("top_k must be positive")

        clean_terms = [t.lower() for t in query_terms if t and t != "__PAD__"]
        slots = dict(query_slots or {})
        if not documents:
            return FusionResult(
                query_id=query_id,
                candidate_pool_size=0,
                hits=(),
                raw_rrf_scores=(),
            )

        doc_tokens_list = [self.tokenize_document(doc) for doc in documents]
        num_docs = len(documents)
        avg_dl = sum(len(toks) for toks in doc_tokens_list) / max(1, num_docs)

        df_counts: Counter[str] = Counter()
        for toks in doc_tokens_list:
            for term in set(toks):
                df_counts[term] += 1

        query_vec = self._build_process_vector(clean_terms, slots)
        bm25_scores: dict[str, float] = {}
        vector_scores: dict[str, float] = {}
        doc_by_id: dict[str, dict[str, Any]] = {}

        unique_q_terms = list(dict.fromkeys(clean_terms))
        for doc, doc_toks in zip(documents, doc_tokens_list):
            doc_id = str(doc.get("doc_id") or "")
            doc_by_id[doc_id] = doc
            tf_counts = Counter(doc_toks)
            dl = len(doc_toks)

            bm25 = 0.0
            for q_term in unique_q_terms:
                tf = tf_counts.get(q_term, 0)
                if tf == 0:
                    continue
                df = df_counts.get(q_term, 0)
                idf = math.log(1.0 + (num_docs - df + 0.5) / (df + 0.5))
                denom = tf + self.bm25_k1 * (1.0 - self.bm25_b + self.bm25_b * (dl / max(1.0, avg_dl)))
                bm25 += idf * ((tf * (self.bm25_k1 + 1.0)) / max(1e-12, denom))

            doc_slots = dict(doc.get("parameters") or {})
            if doc.get("furnace_unit"):
                doc_slots["furnace_unit"] = doc.get("furnace_unit")
            doc_vec = self._build_process_vector(doc_toks, doc_slots)
            cos_sim = self._cosine_similarity(query_vec, doc_vec)

            bm25_scores[doc_id] = bm25 * bm25_scale
            vector_scores[doc_id] = cos_sim * vector_scale

        bm25_order = sorted(doc_by_id, key=lambda did: (-bm25_scores[did], did))
        vec_order = sorted(doc_by_id, key=lambda did: (-vector_scores[did], did))
        bm25_ranks = {did: rank for rank, did in enumerate(bm25_order, start=1)}
        vec_ranks = {did: rank for rank, did in enumerate(vec_order, start=1)}

        fused_candidates: list[tuple[str, float]] = []
        for did in doc_by_id:
            rrf = (
                self.bm25_weight / (self.rrf_k + bm25_ranks[did])
                + self.vector_weight / (self.rrf_k + vec_ranks[did])
            )
            fused_candidates.append((did, rrf))

        fused_candidates.sort(key=lambda item: (-item[1], min(bm25_ranks[item[0]], vec_ranks[item[0]]), item[0]))

        hits: list[FusedClauseHit] = []
        for fused_rank, (did, rrf_score) in enumerate(fused_candidates[:top_k], start=1):
            doc = doc_by_id[did]
            hits.append(
                FusedClauseHit(
                    doc_id=did,
                    clause_code=str(doc.get("clause_code") or ""),
                    title=str(doc.get("title") or ""),
                    revision_id=str(doc.get("revision_id") or ""),
                    classification=str(doc.get("classification") or ""),
                    content=str(doc.get("content") or ""),
                    parameters=dict(doc.get("parameters") or {}),
                    bm25_score=bm25_scores[did],
                    vector_score=vector_scores[did],
                    bm25_rank=bm25_ranks[did],
                    vector_rank=vec_ranks[did],
                    rrf_score=rrf_score,
                    fused_rank=fused_rank,
                )
            )

        return FusionResult(
            query_id=query_id,
            candidate_pool_size=num_docs,
            hits=tuple(hits),
            raw_rrf_scores=tuple(hit.rrf_score for hit in hits),
        )

    def fuse_batch(
        self,
        batch_queries: Sequence[BatchQueryItem],
        documents: Sequence[dict[str, Any]],
        top_k: int = 5,
        pad_token: str = "__PAD__",
    ) -> list[FusionResult]:
        """Run batch-invariant retrieval across mixed-length padded query items."""
        results: list[FusionResult] = []
        for item in batch_queries:
            unmasked = item.unmasked_terms(pad_token=pad_token)
            results.append(
                self.fuse(
                    query_terms=unmasked,
                    documents=documents,
                    query_slots=item.slots,
                    top_k=top_k,
                    query_id=item.query_id,
                )
            )
        return results
