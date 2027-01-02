"""Enhanced multi-passage, multi-sub-query extractive fallback generator."""

from __future__ import annotations

from typing import Any

from src.contracts import QueryPlan
from src.generation.config import GenerationConfig
from src.generation.crag import CRAGDecision
from src.generation.protocols import LexicalFallbackReranker, RerankerProtocol
from src.generation.text_utils import (
    abstain_message,
    ensure_terminal_punctuation,
    extract_clean_sentences,
    has_cjk,
)


def _format_uncovered_note(
    uncovered: tuple[str, ...],
    lang: str,
) -> str:
    if not uncovered:
        return ""
    joined = "; ".join(uncovered)
    if lang == "zh":
        return f"笔记中未涵盖以下部分：{joined}。"
    return f"Your notes do not cover: {joined}."


class EnhancedExtractiveGenerator:
    """Multi-passage, sub-query-covering extractive generator with strict span cleanliness."""

    def __init__(self, config: GenerationConfig) -> None:
        self.config = config

    def generate_draft(
        self,
        plan: QueryPlan,
        crag_decision: CRAGDecision,
        reranker: RerankerProtocol,
        *,
        embedding_provider: Any | None = None,
        previous_answer: str = "",
    ) -> str:
        passages = crag_decision.selected_passages
        if not passages or crag_decision.route == "incorrect":
            return abstain_message(plan.detected_lang)

        sub_queries = plan.sub_queries if plan.sub_queries else (plan.resolved_query,)
        q_is_cjk = plan.detected_lang == "zh" or has_cjk(plan.resolved_query)

        chosen_parts: list[str] = []
        seen_sentences: set[str] = set()
        prev_turn_sentences: set[str] = set()
        if plan.is_followup and previous_answer:
            from src.generation.text_utils import split_sentences, strip_citations
            for prev_s in split_sentences(previous_answer):
                cleaned_prev = strip_citations(prev_s).strip().lower().rstrip(".!?。！？")
                if len(cleaned_prev) >= 12:
                    prev_turn_sentences.add(cleaned_prev)

        for sq in sub_queries:
            if not crag_decision.sub_query_coverage.get(sq, False):
                continue

            # Candidate passage indices (1-based) for this sub-query
            cand_indices = crag_decision.sub_query_best_passages.get(sq)
            if not cand_indices:
                cand_indices = tuple(range(1, min(len(passages), 3) + 1))

            # Collect clean sentences per passage
            per_passage_sents: list[tuple[int, list[str]]] = []
            flat_sents: list[tuple[int, int, str]] = []  # (passage_1idx, sent_idx, text)
            for p_1idx in cand_indices:
                p = passages[p_1idx - 1]
                sents = extract_clean_sentences(p.generation_text, heading_path=p.heading_path)
                if not sents:
                    continue
                per_passage_sents.append((p_1idx, sents))
                for s_idx, s_text in enumerate(sents):
                    flat_sents.append((p_1idx, s_idx, s_text))

            if not flat_sents:
                continue

            # Pre-filter large sentence pools with fast lexical scoring before neural reranking
            if len(flat_sents) > 14:
                lex_scores = LexicalFallbackReranker().score(sq, [t for _, _, t in flat_sents])
                # Always keep first 3 sentences of top passage plus top lexical matches
                ranked_idx = sorted(
                    range(len(flat_sents)),
                    key=lambda i: (lex_scores[i] + (0.08 if flat_sents[i][0] == cand_indices[0] else 0.0)),
                    reverse=True,
                )
                keep_idx = sorted(set(ranked_idx[:12]) | {i for i in range(min(3, len(flat_sents)))})[:14]
                scored_sents = [flat_sents[i] for i in keep_idx]
            else:
                scored_sents = flat_sents

            sent_texts = [t for _, _, t in scored_sents]
            if embedding_provider is not None:
                # Passages were already verified by the neural cross-encoder; rank sentences within them
                # using fast bilingual lexical overlap anchored by the passage's cross-encoder score (<1ms).
                # For follow-up turns, weight the user's new follow-up wording heavily so we don't repeat Turn 1.
                lex_reranker = LexicalFallbackReranker()
                lex_sq = lex_reranker.score(sq, sent_texts)
                if plan.is_followup and plan.original_query.strip() != sq.strip():
                    lex_orig = lex_reranker.score(plan.original_query, sent_texts)
                    lex_sc = [0.65 * lo + 0.35 * lq for lo, lq in zip(lex_orig, lex_sq, strict=True)]
                    sent_scores = [
                        max(0.0, min(1.0, 0.75 * ls + 0.25 * crag_decision.selected_scores[p_1idx - 1]))
                        for (p_1idx, _s_idx, _txt), ls in zip(scored_sents, lex_sc, strict=True)
                    ]
                else:
                    sent_scores = [
                        max(0.0, min(1.0, 0.62 * ls + 0.38 * crag_decision.selected_scores[p_1idx - 1]))
                        for (p_1idx, _s_idx, _txt), ls in zip(scored_sents, lex_sq, strict=True)
                    ]
            else:
                sent_scores = [max(0.0, min(1.0, float(s))) for s in reranker.score(sq, sent_texts)]

            candidates: list[tuple[int, int, str, float]] = []
            for (p_1idx, s_idx, s_text), sc in zip(scored_sents, sent_scores, strict=True):
                if s_text.lower().rstrip('.!?。！？') in seen_sentences or s_text.lower() in seen_sentences:
                    continue
                candidates.append((p_1idx, s_idx, s_text, sc))

            if not candidates:
                continue

            def _rank_key(item: tuple[int, int, str, float]) -> float:
                p_1idx, _s_idx, txt, span_sc = item
                p_sc = crag_decision.selected_scores[p_1idx - 1]
                base = 0.72 * span_sc + 0.28 * p_sc
                if prev_turn_sentences and txt.strip().lower().rstrip(".!?。！？") in prev_turn_sentences:
                    return max(0.0, base - 0.35)
                return base

            candidates.sort(key=_rank_key, reverse=True)

            # Prefer same-language anchor when close in quality
            best_rank = _rank_key(candidates[0])
            same_lang = [
                c for c in candidates
                if has_cjk(c[2]) == q_is_cjk and c[3] >= self.config.attribution_support_threshold
            ]
            anchor = same_lang[0] if (same_lang and _rank_key(same_lang[0]) >= 0.85 * best_rank) else candidates[0]
            if anchor[3] < self.config.attribution_support_threshold * 0.8:
                continue

            # Select up to 3 high-relevance non-duplicate sentences (within 560 chars) to capture multi-fact answers
            selected_for_sq: list[tuple[int, int, str, float]] = [anchor]
            seen_sentences.add(anchor[2].lower())
            char_budget = len(anchor[2])
            min_extra_score = max(self.config.attribution_support_threshold * 0.85, anchor[3] * 0.55)

            for cand in candidates:
                if len(selected_for_sq) >= 3:
                    break
                if cand[2].lower().rstrip('.!?。！？') in seen_sentences or cand[2].lower() in seen_sentences:
                    continue
                if cand[3] < min_extra_score:
                    continue
                if char_budget + len(cand[2]) + 10 > 640:
                    continue
                selected_for_sq.append(cand)
                seen_sentences.add(cand[2].lower())
                char_budget += len(cand[2]) + 10

            # Preserve natural document reading order within the same passage
            selected_for_sq.sort(key=lambda x: (0 if x[0] == anchor[0] else x[0], x[1]))
            for p_1idx, _s_idx, s_text, _sc in selected_for_sq:
                chosen_parts.append(f"{ensure_terminal_punctuation(s_text)} [{p_1idx}]")

        if not chosen_parts:
            return abstain_message(plan.detected_lang)

        # Append explicit uncovered sub-query disclosure in ambiguous partial mode
        if crag_decision.uncovered_sub_queries:
            note = _format_uncovered_note(crag_decision.uncovered_sub_queries, plan.detected_lang)
            if note:
                chosen_parts.append(note)

        return " ".join(chosen_parts)
