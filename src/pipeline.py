"""Unified default RAG pipeline used across API, CLI, Web UI, and Evaluation.

Flow:
  QueryPlanner (rewrite with rich history + decompose + constraints)
  -> per-sub-query SQLiteHybridIndexStore search (persistent FTS5 + usearch HNSW, RRF)
  -> CrossEncoderReranker (bge-reranker-v2-m3-int8 default) + parent expansion
  -> CRAG three-way routing -> AnswerGenerator (Ollama live streaming or extractive fallback)
  -> sentence-level attribution & constraint verification -> GroundedAnswer
"""

from __future__ import annotations

import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from src.config.settings import RagSettings
from src.contracts import GroundedAnswer, QueryPlan
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.generation.config import DEFAULT_OLLAMA_MODEL, GenerationConfig
from src.generation.generator import AnswerGenerator
from src.generation.protocols import (
    EvidencePassage,
    LexicalFallbackReranker,
    RerankerProtocol,
)
from src.index.hybrid_store import RetrievedCandidate, SQLiteHybridIndexStore
from src.llm_client.exceptions import LLMConfigurationError
from src.query.planner import QueryPlanner
from src.query.types import HistoryInput, QueryPlannerConfig
from src.retrieve.cross_encoder import CrossEncoderReranker


@dataclass(frozen=True, slots=True)
class PipelineResult:
    """Complete result from a unified RagPipeline execution."""

    plan: QueryPlan
    grounded: GroundedAnswer
    candidates: tuple[RetrievedCandidate, ...]
    llm_backend: str
    reranked: bool
    retrieval_ms: float
    rerank_ms: float
    generation_ms: float
    total_ms: float


@dataclass(frozen=True, slots=True)
class PipelineEvent:
    """Real-time SSE event yielded by RagPipeline.query_stream()."""

    type: Literal["stage", "meta", "delta", "final"]
    payload: dict[str, Any] | None = None
    result: PipelineResult | None = None


def _fuse_subquery_candidates(
    candidate_lists: Sequence[Sequence[RetrievedCandidate]],
    *,
    rrf_k: int = 60,
    limit: int = 16,
) -> list[RetrievedCandidate]:
    """Fuse ranked candidate lists across sub-queries via Reciprocal Rank Fusion."""
    if not candidate_lists:
        return []
    if len(candidate_lists) == 1:
        return list(candidate_lists[0])[:limit]

    scores: dict[str, float] = {}
    best_cand: dict[str, RetrievedCandidate] = {}
    channels_map: dict[str, set[str]] = {}

    for clist in candidate_lists:
        for rank, cand in enumerate(clist, start=1):
            cid = cand.chunk.chunk_id
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
            channels_map.setdefault(cid, set()).update(cand.channels)
            prev = best_cand.get(cid)
            if prev is None or cand.score > prev.score:
                best_cand[cid] = cand

    ordered_ids = sorted(scores.keys(), key=lambda cid: scores[cid], reverse=True)[:limit]
    fused: list[RetrievedCandidate] = []
    for rank, cid in enumerate(ordered_ids, start=1):
        base = best_cand[cid]
        fused.append(
            RetrievedCandidate(
                chunk=base.chunk,
                score=scores[cid],
                channels=tuple(sorted(channels_map[cid])),
                dense_score=base.dense_score,
                bm25_score=base.bm25_score,
                sparse_score=base.sparse_score,
                rank=rank,
            )
        )
    return fused



def _query_focused_snippet(
    query: str,
    heading_path: str,
    text: str,
    *,
    child_text: str = "",
    max_chars: int = 1100,
) -> str:
    """Build a child-anchored, query-focused passage window so cross-encoder sees the matched child."""
    body = text.strip()
    prefix = f"{heading_path}\n" if heading_path else ""
    budget = max(240, max_chars - len(prefix))
    if len(body) <= budget:
        return f"{prefix}{body}"

    # Anchor on the matched child chunk inside parent_text when available (crucial for cross-lingual & long notes)
    child_clean = child_text.strip()
    if child_clean and child_clean != body:
        anchor = child_clean[:120]
        pos = body.find(anchor)
        if pos >= 0:
            center_start = max(0, pos - max(0, (budget - len(child_clean)) // 2))
            center_end = min(len(body), center_start + budget)
            center_start = max(0, center_end - budget)
            return f"{prefix}{body[center_start:center_end]}"
        if len(child_clean) <= budget:
            return f"{prefix}{child_clean}"
        return f"{prefix}{child_clean[:budget]}"

    import re as _re

    en_terms = [t.lower() for t in _re.findall(r"[A-Za-z0-9_]{3,}", query)]
    cjk_runs = _re.findall(r"[一-鿿]{2,}", query)
    cjk_bigrams = [run[i : i + 2] for run in cjk_runs for i in range(len(run) - 1)]
    terms = en_terms + cjk_bigrams
    if not terms:
        return f"{prefix}{body[:budget]}"
    low = body.lower()
    best_start = 0
    best_hits = -1
    step = 120
    for start in range(0, max(1, len(body) - budget + 1), step):
        win = low[start : start + budget]
        hits = sum(1 for t in terms if t in win)
        if hits > best_hits:
            best_hits = hits
            best_start = start
    return f"{prefix}{body[best_start : best_start + budget]}"

def _interleave_subquery_candidates(
    per_query_lists: Sequence[Sequence[RetrievedCandidate]],
    *,
    rrf_k: int = 60,
    limit: int = 8,
) -> list[RetrievedCandidate]:
    """Ensure every sub-query gets guaranteed representation before filling remaining slots by RRF."""
    if len(per_query_lists) <= 1:
        return _fuse_subquery_candidates(per_query_lists, rrf_k=rrf_k, limit=limit)
    fused_all = _fuse_subquery_candidates(per_query_lists, rrf_k=rrf_k, limit=max(limit * 3, 24))
    by_id = {c.chunk.chunk_id: c for c in fused_all}
    picked: list[RetrievedCandidate] = []
    seen: set[str] = set()
    # Round-robin top-2 from each sub-query first
    for rank_i in range(2):
        for clist in per_query_lists:
            if rank_i < len(clist):
                cid = clist[rank_i].chunk.chunk_id
                if cid not in seen and cid in by_id:
                    seen.add(cid)
                    picked.append(by_id[cid])
                    if len(picked) >= limit:
                        return picked
    for c in fused_all:
        if c.chunk.chunk_id not in seen:
            seen.add(c.chunk.chunk_id)
            picked.append(c)
            if len(picked) >= limit:
                break
    return picked



def _last_answer_from_history(history: HistoryInput) -> str:
    if not history:
        return ""
    last = history[-1]
    if isinstance(last, dict):
        return str(last.get("answer") or "")
    if isinstance(last, tuple) and len(last) >= 2:
        return str(last[1] or "")
    return str(getattr(last, "answer", "") or "")


class RagPipeline:
    """Single coherent RAG orchestrator shared by API, CLI, Web UI, and Eval."""

    def __init__(
        self,
        *,
        store: SQLiteHybridIndexStore,
        settings: RagSettings,
        reranker: RerankerProtocol | None = None,
        planner_rule: QueryPlanner | None = None,
        planner_auto: QueryPlanner | None = None,
        generation_config: GenerationConfig | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self._is_hash = isinstance(store.embedding_provider, HashEmbeddingProvider)

        if reranker is not None:
            self.reranker: RerankerProtocol = reranker
            self._neural_reranker: CrossEncoderReranker | None = (
                reranker if isinstance(reranker, CrossEncoderReranker) else None
            )
        elif self._is_hash or settings.rerank_backend == "lexical":
            self.reranker = LexicalFallbackReranker()
            self._neural_reranker = None
        else:
            ce = CrossEncoderReranker(
                model_name=settings.rerank_model,
                max_candidates=settings.rerank_max_candidates,
                max_tokens=settings.rerank_max_tokens,
            )
            self.reranker = ce
            self._neural_reranker = ce

        self._planner_rule = planner_rule or QueryPlanner(
            QueryPlannerConfig(backend="rule")
        )
        self._planner_auto = planner_auto or QueryPlanner(
            QueryPlannerConfig(
                backend="auto",
                ollama_host=settings.ollama_host,
                ollama_model=settings.ollama_model or DEFAULT_OLLAMA_MODEL,
            )
        )
        self._base_gen_config = generation_config or GenerationConfig(
            ollama_host=settings.ollama_host,
            ollama_model=settings.ollama_model or DEFAULT_OLLAMA_MODEL,
        )

    def _resolve_backend(self, llm_backend: str) -> tuple[str, Literal["auto", "ollama", "extractive"]]:
        choice = (llm_backend or "auto").strip().lower()
        if choice == "openai":
            try:
                self.settings.require_api_key()
            except ValueError as exc:
                raise LLMConfigurationError(str(exc)) from exc
            raise LLMConfigurationError(
                "OpenAI backend is configured via OPENAI_API_KEY; use local or ollama for zero-key grounded generation."
            )
        if choice in {"local", "extractive"}:
            return "local", "extractive"
        if choice == "ollama":
            return "ollama", "ollama"
        # auto mode
        if self.settings.ollama_model:
            return "auto", "auto"
        return "local", "extractive"

    def _select_planner(self, gen_mode: Literal["auto", "ollama", "extractive"]) -> QueryPlanner:
        if gen_mode == "extractive":
            return self._planner_rule
        return self._planner_auto

    def plan_query(
        self,
        question: str,
        *,
        history: HistoryInput = None,
        language: str = "auto",
        gen_mode: Literal["auto", "ollama", "extractive"] = "extractive",
    ) -> QueryPlan:
        planner = self._select_planner(gen_mode)
        plan = planner.plan(question, history=history)
        if language in {"en", "zh"}:
            lang_lit: Literal["en", "zh", "mixed"] = "zh" if language == "zh" else "en"
            plan = replace(plan, detected_lang=lang_lit)
        return plan

    def _expand_to_evidence(
        self,
        candidates: Sequence[RetrievedCandidate],
        rerank_scores: dict[str, float] | None = None,
        rrf_scores: dict[str, float] | None = None,
    ) -> list[EvidencePassage]:
        evidence: list[EvidencePassage] = []
        for cand in candidates:
            rec = cand.chunk
            parent_text = rec.parent_text
            if not parent_text and rec.parent_id:
                parent_rec = self.store.get_parent(rec.parent_id)
                if parent_rec is not None:
                    parent_text = parent_rec.text
            evidence.append(
                EvidencePassage(
                    chunk_id=rec.chunk_id,
                    text=rec.text,
                    score=cand.score,
                    parent_id=rec.parent_id,
                    parent_text=parent_text or rec.text,
                    rel_path=rec.rel_path,
                    heading_path=rec.heading_path,
                    rerank_score=(rerank_scores or {}).get(rec.chunk_id),
                    page_number=rec.page_number,
                    start_line=rec.start_line,
                    end_line=rec.end_line,
                    source=rec.rel_path.rsplit("/", 1)[-1],
                    dense_score=float(cand.dense_score or 0.0),
                    bm25_score=float(cand.bm25_score or 0.0),
                    rrf_score=float((rrf_scores or {}).get(rec.chunk_id, cand.score)),
                    channels=tuple(cand.channels),
                )
            )
        return evidence

    def _retrieve_and_rerank(
        self,
        plan: QueryPlan,
        *,
        mode: Literal["hybrid", "dense", "bm25"] = "hybrid",
        top_k: int = 5,
        enable_rerank: bool | None = None,
        filters: dict[str, object] | None = None,
        query_override: str | None = None,
    ) -> tuple[list[RetrievedCandidate], list[EvidencePassage], float, float, bool]:
        do_rerank = self.settings.enable_rerank if enable_rerank is None else bool(enable_rerank)
        max_cands = max(top_k, self.settings.rerank_max_candidates)
        pool_k = max(max_cands * 2, 16) if do_rerank else max(top_k * 2, 10)

        t_ret0 = time.perf_counter()
        if query_override and query_override.strip():
            sub_queries: tuple[str, ...] = (query_override.strip(),)
        else:
            sub_queries = plan.sub_queries if plan.sub_queries else (plan.resolved_query,)

        search_queries = list(sub_queries)
        if len(sub_queries) > 1 and plan.resolved_query not in search_queries:
            search_queries.append(plan.resolved_query)

        per_query_lists = [
            self.store.search_hybrid(
                sq,
                top_k=pool_k,
                filters=filters,
                mode=mode,
            )
            for sq in search_queries
        ]
        eff_cands = max(max_cands, min(8, len(sub_queries) * 3)) if len(sub_queries) > 1 else max_cands
        fused_wide = _interleave_subquery_candidates(
            per_query_lists,
            rrf_k=self.settings.rrf_k,
            limit=max(eff_cands * 2, 16),
        )
        # Ensure top-3 highest-dense_score candidates enter the rerank pool so cross-lingual
        # semantic hits are never starved out by same-language BM25+dense RRF double-counting.
        if len(fused_wide) > eff_cands:
            top_dense_cands = sorted(
                fused_wide,
                key=lambda c: float(c.dense_score or 0.0),
                reverse=True,
            )[:3]
            picked = list(fused_wide[: max(1, eff_cands - 3)])
            seen_cids = {c.chunk.chunk_id for c in picked}
            for dc in top_dense_cands:
                if dc.chunk.chunk_id not in seen_cids and len(picked) < eff_cands:
                    picked.append(dc)
                    seen_cids.add(dc.chunk.chunk_id)
            for fc in fused_wide:
                if fc.chunk.chunk_id not in seen_cids and len(picked) < eff_cands:
                    picked.append(fc)
                    seen_cids.add(fc.chunk.chunk_id)
            fused = picked
        else:
            fused = fused_wide
        retrieval_ms = (time.perf_counter() - t_ret0) * 1000.0

        t_rr0 = time.perf_counter()
        reranked = False
        rerank_scores: dict[str, float] = {}
        rrf_scores: dict[str, float] = {c.chunk.chunk_id: float(c.score) for c in fused}
        if do_rerank and fused and self._neural_reranker is not None:
            reranked = True
            passages = [
                _query_focused_snippet(
                    plan.resolved_query,
                    c.chunk.heading_path,
                    c.chunk.parent_text or c.chunk.text,
                    child_text=c.chunk.text,
                )
                for c in fused
            ]
            # Run the cross-encoder exactly ONCE per query on the RRF-fused top-k pool
            scores = self._neural_reranker.score(plan.resolved_query, passages)
            rerank_scores = {
                cand.chunk.chunk_id: float(sc)
                for cand, sc in zip(fused, scores, strict=True)
            }
            scored = [
                RetrievedCandidate(
                    chunk=cand.chunk,
                    score=float(sc),
                    channels=cand.channels,
                    dense_score=cand.dense_score,
                    bm25_score=cand.bm25_score,
                    sparse_score=cand.sparse_score,
                    rank=0,
                )
                for cand, sc in zip(fused, scores, strict=True)
            ]
            scored.sort(key=lambda c: c.score, reverse=True)
            fused = [
                RetrievedCandidate(
                    chunk=c.chunk,
                    score=c.score,
                    channels=c.channels,
                    dense_score=c.dense_score,
                    bm25_score=c.bm25_score,
                    sparse_score=c.sparse_score,
                    rank=idx,
                )
                for idx, c in enumerate(scored[: max(top_k, self._base_gen_config.max_evidence_passages)], start=1)
            ]
        else:
            fused = fused[: max(top_k, self._base_gen_config.max_evidence_passages)]
        rerank_ms = (time.perf_counter() - t_rr0) * 1000.0

        evidence = self._expand_to_evidence(fused, rerank_scores=rerank_scores, rrf_scores=rrf_scores)
        return fused, evidence, retrieval_ms, rerank_ms, reranked

    def warmup(self) -> dict[str, float]:
        """Preload embedding provider and neural reranker at server startup to eliminate cold-start spikes."""
        timings: dict[str, float] = {}
        t_emb = time.perf_counter()
        try:
            self.store.embedding_provider.embed(["warmup"])
        except Exception:
            pass
        timings["embedder_ms"] = round((time.perf_counter() - t_emb) * 1000.0, 2)

        t_rr = time.perf_counter()
        if self._neural_reranker is not None:
            try:
                self._neural_reranker.warmup()
            except Exception:
                pass
        timings["reranker_ms"] = round((time.perf_counter() - t_rr) * 1000.0, 2)
        timings["total_ms"] = round(timings["embedder_ms"] + timings["reranker_ms"], 2)
        return timings

    def _build_generator(self, gen_mode: Literal["auto", "ollama", "extractive"]) -> AnswerGenerator:
        gen_cfg = replace(
            self._base_gen_config,
            mode=gen_mode,
            ollama_host=self.settings.ollama_host,
            ollama_model=self.settings.ollama_model or DEFAULT_OLLAMA_MODEL,
        )
        return AnswerGenerator(config=gen_cfg, reranker=self.reranker, embedding_provider=self.store.embedding_provider)

    def _merge_latency(
        self,
        grounded: GroundedAnswer,
        *,
        plan_ms: float,
        retrieval_ms: float,
        rerank_ms: float,
        total_ms: float,
    ) -> GroundedAnswer:
        merged = dict(grounded.latency_ms)
        merged["query_plan"] = round(plan_ms, 2)
        merged["retrieve"] = round(retrieval_ms, 2)
        merged["rerank"] = round(rerank_ms, 2)
        merged.setdefault("generate", 0.0)
        merged.setdefault("verify", 0.0)
        merged["total"] = round(total_ms, 2)
        return replace(grounded, latency_ms=merged)

    def query(
        self,
        question: str,
        *,
        history: HistoryInput = None,
        mode: Literal["hybrid", "dense", "bm25"] = "hybrid",
        top_k: int = 5,
        enable_rerank: bool | None = None,
        llm_backend: str = "auto",
        filters: dict[str, object] | None = None,
        language: str = "auto",
        query_override: str | None = None,
    ) -> PipelineResult:
        """Execute the full unified RAG pipeline synchronously."""
        t0 = time.perf_counter()
        backend_label, gen_mode = self._resolve_backend(llm_backend)

        t_plan0 = time.perf_counter()
        plan = self.plan_query(question, history=history, language=language, gen_mode=gen_mode)
        plan_ms = (time.perf_counter() - t_plan0) * 1000.0

        candidates, evidence, retrieval_ms, rerank_ms, reranked = self._retrieve_and_rerank(
            plan,
            mode=mode,
            top_k=top_k,
            enable_rerank=enable_rerank,
            filters=filters,
            query_override=query_override,
        )

        generator = self._build_generator(gen_mode)
        t_gen0 = time.perf_counter()
        grounded = generator.generate(plan, evidence, previous_answer=_last_answer_from_history(history))
        generation_ms = (time.perf_counter() - t_gen0) * 1000.0
        total_ms = (time.perf_counter() - t0) * 1000.0

        grounded = self._merge_latency(
            grounded,
            plan_ms=plan_ms,
            retrieval_ms=retrieval_ms,
            rerank_ms=rerank_ms,
            total_ms=total_ms,
        )
        effective_backend = "ollama" if grounded.mode_used == "ollama" else backend_label
        return PipelineResult(
            plan=plan,
            grounded=grounded,
            candidates=tuple(candidates),
            llm_backend=effective_backend,
            reranked=reranked,
            retrieval_ms=round(retrieval_ms, 2),
            rerank_ms=round(rerank_ms, 2),
            generation_ms=round(generation_ms, 2),
            total_ms=round(total_ms, 2),
        )

    def query_stream(
        self,
        question: str,
        *,
        history: HistoryInput = None,
        mode: Literal["hybrid", "dense", "bm25"] = "hybrid",
        top_k: int = 5,
        enable_rerank: bool | None = None,
        llm_backend: str = "auto",
        filters: dict[str, object] | None = None,
        language: str = "auto",
        query_override: str | None = None,
    ) -> Iterator[PipelineEvent]:
        """Execute the unified RAG pipeline yielding live stages, real tokens, and final result."""
        t0 = time.perf_counter()
        backend_label, gen_mode = self._resolve_backend(llm_backend)

        yield PipelineEvent(type="stage", payload={"stage": "planning"})
        t_plan0 = time.perf_counter()
        plan = self.plan_query(question, history=history, language=language, gen_mode=gen_mode)
        plan_ms = (time.perf_counter() - t_plan0) * 1000.0

        yield PipelineEvent(
            type="stage",
            payload={
                "stage": "retrieving",
                "resolved_question": plan.resolved_query if plan.resolved_query != plan.original_query else None,
                "sub_queries": list(plan.sub_queries),
            },
        )
        candidates, evidence, retrieval_ms, rerank_ms, reranked = self._retrieve_and_rerank(
            plan,
            mode=mode,
            top_k=top_k,
            enable_rerank=enable_rerank,
            filters=filters,
            query_override=query_override,
        )

        yield PipelineEvent(
            type="meta",
            payload={
                "mode_used": "ollama" if gen_mode == "ollama" else ("ollama" if (gen_mode == "auto" and self.settings.ollama_model) else "extractive"),
                "llm_backend": backend_label,
                "resolved_question": plan.resolved_query if plan.resolved_query != plan.original_query else None,
                "sub_queries": list(plan.sub_queries),
                "reranked": reranked,
                "candidate_count": len(candidates),
            },
        )
        yield PipelineEvent(type="stage", payload={"stage": "generating"})

        generator = self._build_generator(gen_mode)
        t_gen0 = time.perf_counter()
        final_grounded: GroundedAnswer | None = None
        for chunk in generator.generate_stream(plan, evidence, previous_answer=_last_answer_from_history(history)):
            if chunk.type == "token" and chunk.delta:
                yield PipelineEvent(type="delta", payload={"text": chunk.delta})
            elif chunk.type == "final" and chunk.result is not None:
                final_grounded = chunk.result
        generation_ms = (time.perf_counter() - t_gen0) * 1000.0
        total_ms = (time.perf_counter() - t0) * 1000.0

        if final_grounded is None:
            final_grounded = generator.generate(plan, evidence)

        yield PipelineEvent(type="stage", payload={"stage": "verifying"})
        final_grounded = self._merge_latency(
            final_grounded,
            plan_ms=plan_ms,
            retrieval_ms=retrieval_ms,
            rerank_ms=rerank_ms,
            total_ms=total_ms,
        )
        effective_backend = "ollama" if final_grounded.mode_used == "ollama" else backend_label
        result = PipelineResult(
            plan=plan,
            grounded=final_grounded,
            candidates=tuple(candidates),
            llm_backend=effective_backend,
            reranked=reranked,
            retrieval_ms=round(retrieval_ms, 2),
            rerank_ms=round(rerank_ms, 2),
            generation_ms=round(generation_ms, 2),
            total_ms=round(total_ms, 2),
        )
        yield PipelineEvent(type="final", result=result)

