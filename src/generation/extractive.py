"""Enhanced multi-passage, multi-sub-query extractive fallback generator."""

from __future__ import annotations

from src.contracts import QueryPlan
from src.generation.config import GenerationConfig
from src.generation.crag import CRAGDecision
from src.generation.protocols import RerankerProtocol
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
    ) -> str:
        passages = crag_decision.selected_passages
        if not passages or crag_decision.route == "incorrect":
            return abstain_message(plan.detected_lang)

        sub_queries = plan.sub_queries if plan.sub_queries else (plan.resolved_query,)
        q_is_cjk = plan.detected_lang == "zh" or has_cjk(plan.resolved_query)

        chosen_parts: list[str] = []
        seen_sentences: set[str] = set()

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

            # Score every individual sentence against this sub-query
            sent_texts = [t for _, _, t in flat_sents]
            sent_scores = [max(0.0, min(1.0, float(s))) for s in reranker.score(sq, sent_texts)]

            # Index individual scores by (passage_1idx, sent_idx)
            score_lookup: dict[tuple[int, int], float] = {
                (p_1idx, s_idx): sc
                for (p_1idx, s_idx, _), sc in zip(flat_sents, sent_scores, strict=True)
            }
            best_single = max(sent_scores) if sent_scores else 0.0

            # Build candidate spans: all single sentences + validated 2-sentence windows.
            # A 2-sentence window is ONLY allowed when BOTH sentences are individually relevant,
            # preventing irrelevant preceding/trailing sentences from leaking into the answer.
            min_pair_member = max(self.config.attribution_support_threshold * 0.85, best_single * 0.65)
            candidate_spans: list[tuple[int, str, float]] = []  # (passage_1idx, text, single_floor_score)

            for (p_1idx, _s_idx, s_text), sc in zip(flat_sents, sent_scores, strict=True):
                if s_text.lower() in seen_sentences:
                    continue
                candidate_spans.append((p_1idx, s_text, sc))

            pair_candidates: list[tuple[int, str]] = []
            for p_1idx, sents in per_passage_sents:
                for i in range(len(sents) - 1):
                    s1, s2 = sents[i], sents[i + 1]
                    if s1.lower() in seen_sentences or s2.lower() in seen_sentences:
                        continue
                    sc1 = score_lookup[(p_1idx, i)]
                    sc2 = score_lookup[(p_1idx, i + 1)]
                    if sc1 >= min_pair_member and sc2 >= min_pair_member:
                        combined = f"{ensure_terminal_punctuation(s1)} {ensure_terminal_punctuation(s2)}"
                        if len(combined) <= 460:
                            pair_candidates.append((p_1idx, combined))

            if pair_candidates:
                pair_scores = [
                    max(0.0, min(1.0, float(s)))
                    for s in reranker.score(sq, [txt for _, txt in pair_candidates])
                ]
                for (p_1idx, txt), p_sc in zip(pair_candidates, pair_scores, strict=True):
                    # Slight tie-break bonus only when the pair beats or matches single best
                    candidate_spans.append((p_1idx, txt, min(1.0, p_sc + 0.02)))

            if not candidate_spans:
                continue

            # Rank by score (anchored by passage query relevance)
            def _rank_key(item: tuple[int, str, float]) -> float:
                p_1idx, txt, span_sc = item
                p_sc = crag_decision.selected_scores[p_1idx - 1]
                return 0.72 * span_sc + 0.28 * p_sc

            candidate_spans.sort(key=_rank_key, reverse=True)

            # Prefer same-language span when close in quality
            best_rank = _rank_key(candidate_spans[0])
            same_lang = [
                c for c in candidate_spans
                if has_cjk(c[1]) == q_is_cjk and c[2] >= self.config.attribution_support_threshold
            ]
            if same_lang and _rank_key(same_lang[0]) >= 0.85 * best_rank:
                chosen = same_lang[0]
            else:
                chosen = candidate_spans[0]

            p_1idx, chosen_text, chosen_score = chosen
            if chosen_score < self.config.attribution_support_threshold * 0.8:
                continue

            # Cite every sentence in the chosen span
            seen_sentences.add(chosen_text.lower())
            # Also mark constituent sentences as seen
            for p_i, sents in per_passage_sents:
                if p_i == p_1idx:
                    for s in sents:
                        if s in chosen_text:
                            seen_sentences.add(s.lower())

            cited_span = f"{ensure_terminal_punctuation(chosen_text)} [{p_1idx}]"
            chosen_parts.append(cited_span)

        if not chosen_parts:
            return abstain_message(plan.detected_lang)

        # Append explicit uncovered sub-query disclosure in ambiguous partial mode
        if crag_decision.uncovered_sub_queries:
            note = _format_uncovered_note(crag_decision.uncovered_sub_queries, plan.detected_lang)
            if note:
                chosen_parts.append(note)

        return " ".join(chosen_parts)
