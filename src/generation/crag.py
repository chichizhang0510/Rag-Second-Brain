"""CRAG three-way evidence router (Correct / Ambiguous / Incorrect)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from src.contracts import QueryPlan
from src.generation.config import GenerationConfig
from src.generation.protocols import NormalizedPassage, RerankerProtocol

CRAGRoute = Literal["correct", "ambiguous", "incorrect"]


@dataclass(frozen=True, slots=True)
class CRAGDecision:
    """Routing decision and selected evidence passages for generation."""

    route: CRAGRoute
    top_score: float
    selected_passages: tuple[NormalizedPassage, ...]
    selected_scores: tuple[float, ...]
    sub_query_coverage: dict[str, bool]
    sub_query_best_passages: dict[str, tuple[int, ...]]
    uncovered_sub_queries: tuple[str, ...]


def deduplicate_passages(passages: list[NormalizedPassage]) -> list[NormalizedPassage]:
    """Keep one highest-scored candidate per parent_id (preserving order of best score)."""
    best_by_parent: dict[str, NormalizedPassage] = {}
    order: list[str] = []
    for p in passages:
        key = p.parent_id or p.chunk_id
        existing = best_by_parent.get(key)
        if existing is None:
            best_by_parent[key] = p
            order.append(key)
        else:
            p_score = p.rerank_score if p.rerank_score is not None else p.initial_score
            e_score = existing.rerank_score if existing.rerank_score is not None else existing.initial_score
            if p_score > e_score or (p_score == e_score and len(p.generation_text) > len(existing.generation_text)):
                best_by_parent[key] = p
    return [best_by_parent[k] for k in order]


class CRAGRouter:
    """Three-way CRAG evidence router using reranker scores and per-sub-query coverage."""

    def __init__(self, config: GenerationConfig) -> None:
        self.config = config

    def route(
        self,
        plan: QueryPlan,
        passages: list[NormalizedPassage],
        reranker: RerankerProtocol,
        *,
        missing_by_subquery: dict[str, tuple[str, ...]] | None = None,
        embedding_provider: Any | None = None,
    ) -> CRAGDecision:
        sub_queries = plan.sub_queries if plan.sub_queries else (plan.resolved_query,)
        missing_map = missing_by_subquery or {}

        if not passages:
            return CRAGDecision(
                route="incorrect",
                top_score=0.0,
                selected_passages=(),
                selected_scores=(),
                sub_query_coverage={sq: False for sq in sub_queries},
                sub_query_best_passages={sq: () for sq in sub_queries},
                uncovered_sub_queries=tuple(sub_queries),
            )

        deduped = deduplicate_passages(passages)
        scoring_texts = [p.scoring_text for p in deduped]

        # Reuse pre-computed neural rerank scores when available (avoids redundant cross-encoder pass)
        if all(p.rerank_score is not None for p in deduped):
            main_scores = [max(0.0, min(1.0, float(p.rerank_score or 0.0))) for p in deduped]
        else:
            main_scores = [max(0.0, min(1.0, float(s))) for s in reranker.score(plan.resolved_query, scoring_texts)]

        # Score each sub-query independently so multi-part questions don't lose sub-parts
        sq_scores: dict[str, list[float]] = {}
        for sq in sub_queries:
            if len(sub_queries) == 1 and sq.strip() == plan.resolved_query.strip():
                sq_scores[sq] = list(main_scores)
            else:
                if embedding_provider is not None and all(p.rerank_score is not None for p in deduped):
                    from src.generation.protocols import LexicalFallbackReranker

                    lex_sq = LexicalFallbackReranker().score(sq, scoring_texts)
                    sq_scores[sq] = [
                        max(0.0, min(1.0, 0.55 * ls + 0.45 * ms))
                        for ls, ms in zip(lex_sq, main_scores, strict=True)
                    ]
                else:
                    sq_scores[sq] = [max(0.0, min(1.0, float(s))) for s in reranker.score(sq, scoring_texts)]

        # Determine per-sub-query coverage
        sub_query_coverage: dict[str, bool] = {}
        for sq in sub_queries:
            if missing_map.get(sq):
                sub_query_coverage[sq] = False
                continue
            best_sq = max(sq_scores[sq]) if sq_scores[sq] else 0.0
            sub_query_coverage[sq] = best_sq >= self.config.subquery_coverage_threshold

        # Combine main score and best sub-query score for each passage
        effective_scores: list[float] = []
        for idx in range(len(deduped)):
            best_sq_for_p = max(sq_scores[sq][idx] for sq in sub_queries)
            effective_scores.append(max(main_scores[idx], best_sq_for_p))

        top_score = max(effective_scores) if effective_scores else 0.0
        uncovered = tuple(sq for sq in sub_queries if not sub_query_coverage[sq])
        any_covered = any(sub_query_coverage.values())

        # Select passages with per-sub-query quota first so every covered sub-query is represented
        chosen_indices: list[int] = []
        seen_idx: set[int] = set()
        floor = max(0.15, self.config.crag_ambiguous_threshold * 0.6)

        for sq in sub_queries:
            if not sub_query_coverage[sq]:
                continue
            ranked_sq = sorted(range(len(deduped)), key=lambda i: sq_scores[sq][i], reverse=True)
            added_for_sq = 0
            for idx in ranked_sq:
                if sq_scores[sq][idx] < floor:
                    break
                if idx not in seen_idx:
                    seen_idx.add(idx)
                    chosen_indices.append(idx)
                added_for_sq += 1
                if added_for_sq >= 2 or len(chosen_indices) >= self.config.max_evidence_passages:
                    break

        # Fill remaining slots by effective score
        if len(chosen_indices) < self.config.max_evidence_passages:
            ranked_all = sorted(range(len(deduped)), key=lambda i: effective_scores[i], reverse=True)
            for idx in ranked_all:
                if len(chosen_indices) >= self.config.max_evidence_passages:
                    break
                if idx not in seen_idx and effective_scores[idx] >= floor:
                    seen_idx.add(idx)
                    chosen_indices.append(idx)

        # Always keep at least top-1 if above abstain floor
        if not chosen_indices and top_score >= self.config.crag_ambiguous_threshold:
            best_idx = max(range(len(deduped)), key=lambda i: effective_scores[i])
            chosen_indices.append(best_idx)

        # Order selected passages by descending effective score
        chosen_indices.sort(key=lambda i: effective_scores[i], reverse=True)
        selected_passages = tuple(deduped[i] for i in chosen_indices)
        selected_scores = tuple(effective_scores[i] for i in chosen_indices)

        # Map each sub-query to 1-based indices within selected_passages
        orig_to_sel = {orig_i: sel_i + 1 for sel_i, orig_i in enumerate(chosen_indices)}
        sub_query_best_passages: dict[str, tuple[int, ...]] = {}
        for sq in sub_queries:
            ranked_sel = sorted(
                chosen_indices,
                key=lambda i: sq_scores[sq][i],
                reverse=True,
            )
            sub_query_best_passages[sq] = tuple(
                orig_to_sel[i] for i in ranked_sel if sq_scores[sq][i] >= floor
            )[:3]

        # Three-way CRAG decision
        if top_score < self.config.crag_ambiguous_threshold or not any_covered or not selected_passages:
            route: CRAGRoute = "incorrect"
        elif top_score >= self.config.crag_correct_threshold and not uncovered:
            route = "correct"
        else:
            route = "ambiguous"

        return CRAGDecision(
            route=route,
            top_score=top_score,
            selected_passages=selected_passages,
            selected_scores=selected_scores,
            sub_query_coverage=sub_query_coverage,
            sub_query_best_passages=sub_query_best_passages,
            uncovered_sub_queries=uncovered,
        )
