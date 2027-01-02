"""Enhanced multi-passage, multi-sub-query extractive fallback generator."""

from __future__ import annotations

import math
from typing import Any

from src.contracts import QueryPlan
from src.generation.config import GenerationConfig
from src.generation.crag import CRAGDecision
from src.generation.protocols import LexicalFallbackReranker, RerankerProtocol, _content_terms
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


def _cosine_sim(a: list[float] | Any, b: list[float] | Any) -> float:
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b, strict=False):
        fx = float(x)
        fy = float(y)
        dot += fx * fy
        na += fx * fx
        nb += fy * fy
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (math.sqrt(na) * math.sqrt(nb))))


def _is_repeated_from_prev(
    sentence: str,
    prev_exact: set[str],
    prev_term_sets: list[set[str]],
) -> bool:
    norm = sentence.strip().lower().rstrip(".!?。！？")
    if norm in prev_exact:
        return True
    if not prev_term_sets:
        return False
    s_terms = _content_terms(norm)
    if len(s_terms) < 4:
        return False
    for pt in prev_term_sets:
        if not pt:
            continue
        inter = len(s_terms & pt)
        union = len(s_terms | pt)
        if union > 0 and (inter / union) >= 0.65:
            return True
        if inter / len(s_terms) >= 0.80:
            return True
    return False


class EnhancedExtractiveGenerator:
    """Multi-passage, sub-query-covering extractive generator with semantic sentence ranking."""

    def __init__(self, config: GenerationConfig) -> None:
        self.config = config

    def _score_sentences_semantic(
        self,
        query: str,
        sent_texts: list[str],
        embedding_provider: Any,
    ) -> list[float] | None:
        """Compute multilingual cosine similarities using the loaded embedding provider."""
        if not sent_texts:
            return []
        try:
            embed_fn = getattr(embedding_provider, "embed", None)
            if callable(embed_fn):
                vecs = embed_fn([query, *sent_texts])
                if len(vecs) != len(sent_texts) + 1:
                    return None
                q_vec = vecs[0]
                return [_cosine_sim(q_vec, sv) for sv in vecs[1:]]
            embed_q = getattr(embedding_provider, "embed_query", None)
            embed_docs = getattr(embedding_provider, "embed_texts", None) or getattr(
                embedding_provider, "embed_documents", None
            )
            if not callable(embed_q) or not callable(embed_docs):
                return None
            q_vec = embed_q(query)
            s_vecs = embed_docs(sent_texts)
            if len(s_vecs) != len(sent_texts):
                return None
            return [_cosine_sim(q_vec, sv) for sv in s_vecs]
        except Exception:
            return None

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
        prev_turn_term_sets: list[set[str]] = []
        if plan.is_followup and previous_answer:
            from src.generation.text_utils import split_sentences, strip_citations

            for prev_s in split_sentences(previous_answer):
                cleaned_prev = strip_citations(prev_s).strip().lower().rstrip(".!?。！？")
                if len(cleaned_prev) >= 12:
                    prev_turn_sentences.add(cleaned_prev)
                    pt = _content_terms(cleaned_prev)
                    if len(pt) >= 3:
                        prev_turn_term_sets.append(pt)

        for sq in sub_queries:
            if not crag_decision.sub_query_coverage.get(sq, False):
                continue

            cand_indices = crag_decision.sub_query_best_passages.get(sq)
            if not cand_indices:
                cand_indices = tuple(range(1, min(len(passages), 3) + 1))

            flat_sents: list[tuple[int, int, str]] = []
            for p_1idx in cand_indices:
                p = passages[p_1idx - 1]
                sents = extract_clean_sentences(p.generation_text, heading_path=p.heading_path)
                if not sents:
                    continue
                for s_idx, s_text in enumerate(sents):
                    flat_sents.append((p_1idx, s_idx, s_text))

            if not flat_sents:
                continue

            # Pre-filter very large sentence pools while preserving top-passage coverage
            if len(flat_sents) > 12:
                lex_scores = LexicalFallbackReranker().score(sq, [t for _, _, t in flat_sents])
                ranked_idx = sorted(
                    range(len(flat_sents)),
                    key=lambda i: (lex_scores[i] + (0.08 if flat_sents[i][0] == cand_indices[0] else 0.0)),
                    reverse=True,
                )
                keep_idx = sorted(set(ranked_idx[:9]) | {i for i in range(min(4, len(flat_sents)))})[:12]
                scored_sents = [flat_sents[i] for i in keep_idx]
            else:
                scored_sents = flat_sents

            sent_texts = [t for _, _, t in scored_sents]
            if embedding_provider is not None:
                lex_reranker = LexicalFallbackReranker()
                lex_sq = lex_reranker.score(sq, sent_texts)
                if plan.is_followup and plan.original_query.strip() != sq.strip():
                    lex_orig = lex_reranker.score(plan.original_query, sent_texts)
                    lex_sc = [0.75 * lo + 0.25 * lq for lo, lq in zip(lex_orig, lex_sq, strict=True)]
                    sem_query = plan.original_query
                else:
                    lex_sc = lex_sq
                    sem_query = sq

                # Fast path: skip neural sentence embedding on confident same-script lexical hits (<1ms)
                is_cross_script = any(has_cjk(st) != q_is_cjk for st in sent_texts[:4])
                need_semantic = is_cross_script or (max(lex_sc, default=0.0) < 0.35)
                if need_semantic:
                    top_k_idx = sorted(range(len(sent_texts)), key=lambda i: lex_sc[i], reverse=True)[:6]
                    sub_texts = [sent_texts[i][:240] for i in top_k_idx]
                    sub_sem = self._score_sentences_semantic(sem_query, sub_texts, embedding_provider)
                    if sub_sem is not None:
                        sem_sq = [0.0] * len(sent_texts)
                        for i_orig, sc_val in zip(top_k_idx, sub_sem, strict=True):
                            sem_sq[i_orig] = sc_val
                    else:
                        sem_sq = None
                else:
                    sem_sq = None

                if sem_sq is not None:
                    sent_scores = [
                        max(
                            0.0,
                            min(
                                1.0,
                                0.52 * sm
                                + 0.30 * ls
                                + 0.18 * crag_decision.selected_scores[p_1idx - 1],
                            ),
                        )
                        for (p_1idx, _s_idx, _txt), sm, ls in zip(scored_sents, sem_sq, lex_sc, strict=True)
                    ]
                else:
                    sent_scores = [
                        max(0.0, min(1.0, 0.62 * ls + 0.38 * crag_decision.selected_scores[p_1idx - 1]))
                        for (p_1idx, _s_idx, _txt), ls in zip(scored_sents, lex_sc, strict=True)
                    ]
            else:
                sent_scores = [max(0.0, min(1.0, float(s))) for s in reranker.score(sq, sent_texts)]

            candidates: list[tuple[int, int, str, float]] = []
            for (p_1idx, s_idx, s_text), sc in zip(scored_sents, sent_scores, strict=True):
                norm_s = s_text.lower().rstrip(".!?。！？")
                if norm_s in seen_sentences or s_text.lower() in seen_sentences:
                    continue
                candidates.append((p_1idx, s_idx, s_text, sc))

            if not candidates:
                continue

            # For follow-ups, strictly prefer non-repeated sentences when any exist
            if prev_turn_sentences or prev_turn_term_sets:
                fresh = [
                    c for c in candidates
                    if not _is_repeated_from_prev(c[2], prev_turn_sentences, prev_turn_term_sets)
                ]
                if fresh:
                    candidates = fresh

            def _rank_key(item: tuple[int, int, str, float]) -> float:
                p_1idx, _s_idx, _txt, span_sc = item
                p_sc = crag_decision.selected_scores[p_1idx - 1]
                return 0.78 * span_sc + 0.22 * p_sc

            candidates.sort(key=_rank_key, reverse=True)

            # Prefer same-language anchor when close in quality
            best_rank = _rank_key(candidates[0])
            same_lang = [
                c for c in candidates
                if has_cjk(c[2]) == q_is_cjk and c[3] >= self.config.attribution_support_threshold * 0.85
            ]
            anchor = same_lang[0] if (same_lang and _rank_key(same_lang[0]) >= 0.88 * best_rank) else candidates[0]
            min_anchor = 0.08 if crag_decision.route == 'ambiguous' else min(self.config.attribution_support_threshold * 0.75, 0.24)
            if anchor[3] < min_anchor:
                continue

            # Select up to 4 high-relevance non-duplicate sentences (within 780 chars)
            selected_for_sq: list[tuple[int, int, str, float]] = [anchor]
            seen_sentences.add(anchor[2].lower().rstrip(".!?。！？"))
            char_budget = len(anchor[2])
            min_extra_score = max(min_anchor, anchor[3] * 0.62)

            for cand in candidates:
                if len(selected_for_sq) >= 4:
                    break
                norm_c = cand[2].lower().rstrip(".!?。！？")
                if norm_c in seen_sentences or cand[2].lower() in seen_sentences:
                    continue
                if (prev_turn_sentences or prev_turn_term_sets) and _is_repeated_from_prev(
                    cand[2], prev_turn_sentences, prev_turn_term_sets
                ):
                    continue
                if cand[3] < min_extra_score:
                    continue
                if char_budget + len(cand[2]) + 10 > 780:
                    continue
                selected_for_sq.append(cand)
                seen_sentences.add(norm_c)
                char_budget += len(cand[2]) + 10

            # Preserve natural document reading order for standalone queries;
            # on follow-ups, keep the follow-up anchor first so Turn 2 leads with the new topic.
            if not plan.is_followup:
                selected_for_sq.sort(key=lambda x: (0 if x[0] == anchor[0] else x[0], x[1]))
            for p_1idx, _s_idx, s_text, _sc in selected_for_sq:
                chosen_parts.append(f"{ensure_terminal_punctuation(s_text)} [{p_1idx}]")

        if not chosen_parts:
            return abstain_message(plan.detected_lang)

        # Cross-lingual extractive framing: when all selected evidence is in another language,
        # frame the opening in the question's language while preserving verbatim cited evidence.
        evidence_body = " ".join(chosen_parts)
        if plan.detected_lang == "zh" and not has_cjk(evidence_body):
            chosen_parts[0] = f"根据英文笔记中的相关内容：{chosen_parts[0]}"
        elif plan.detected_lang == "en" and has_cjk(evidence_body) and all(has_cjk(p) for p in chosen_parts):
            chosen_parts[0] = f"Based on your Chinese notes: {chosen_parts[0]}"

        if crag_decision.uncovered_sub_queries:
            note = _format_uncovered_note(crag_decision.uncovered_sub_queries, plan.detected_lang)
            if note:
                chosen_parts.append(note)

        return " ".join(chosen_parts)
