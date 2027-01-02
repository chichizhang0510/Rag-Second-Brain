"""Sentence-level attribution guard and evidence-level calibration."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from src.generation.config import GenerationConfig
from src.generation.crag import CRAGDecision
from src.generation.protocols import NormalizedPassage, RerankerProtocol
from src.generation.text_utils import (
    abstain_message,
    ensure_terminal_punctuation,
    extract_citation_indices,
    renumber_citations_compact,
    split_sentences,
    strip_citations,
)

_DISCLOSURE_RE = re.compile(
    r"(?:notes? do not (?:cover|mention|contain)|not covered in (?:your|the) notes|"
    r"笔记中未(?:涵盖|提到|找到)|知识库中未(?:涵盖|提到|找到))",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class SentenceCheck:
    """Attribution check outcome for a single generated sentence."""

    sentence: str
    cited_indices: tuple[int, ...]
    score: float
    supported: bool
    dropped: bool


@dataclass(frozen=True, slots=True)
class AttributionResult:
    """Verified answer, compacted citations, sentence attribution scores, and calibrated evidence level."""

    answer: str
    citations: tuple[dict[str, object], ...]
    sentence_attribution: tuple[float, ...]
    evidence_level: Literal["high", "medium", "abstain"]
    abstained: bool
    dropped_count: int
    checks: tuple[SentenceCheck, ...]


def _build_citation_dict(index: int, passage: NormalizedPassage, score: float) -> dict[str, object]:
    snippet = passage.generation_text[:280].strip()
    return {
        "index": index,
        "chunk_id": passage.chunk_id,
        "parent_id": passage.parent_id,
        "rel_path": passage.rel_path,
        "heading_path": passage.heading_path,
        "snippet": snippet,
        "score": round(float(score), 4),
        "page_number": passage.page_number,
        "start_line": passage.start_line,
        "end_line": passage.end_line,
    }


class SentenceAttributionGuard:
    """Verifies every generated sentence against its cited passage(s) via the reranker."""

    def __init__(self, config: GenerationConfig) -> None:
        self.config = config

    def verify(
        self,
        draft_answer: str,
        crag_decision: CRAGDecision,
        reranker: RerankerProtocol,
        *,
        lang: Literal["en", "zh", "mixed"] = "en",
        has_any_conflict: bool = False,
    ) -> AttributionResult:
        passages = crag_decision.selected_passages
        passage_scores = crag_decision.selected_scores

        if not draft_answer.strip() or not passages:
            return AttributionResult(
                answer=abstain_message(lang),
                citations=(),
                sentence_attribution=(),
                evidence_level="abstain",
                abstained=True,
                dropped_count=0,
                checks=(),
            )

        sentences = split_sentences(draft_answer)
        if not sentences:
            return AttributionResult(
                answer=abstain_message(lang),
                citations=(),
                sentence_attribution=(),
                evidence_level="abstain",
                abstained=True,
                dropped_count=0,
                checks=(),
            )

        num_passages = len(passages)
        passage_texts = [p.scoring_text for p in passages]
        checks: list[SentenceCheck] = []
        kept_sentences: list[str] = []
        kept_scores: list[float] = []
        kept_disclosure_sentences: list[str] = []
        cited_source_scores: list[float] = []
        dropped_count = 0

        for sent in sentences:
            clean_sent = strip_citations(sent)
            if not clean_sent or len(clean_sent) < 4:
                continue

            # Preserve honest missing-coverage disclosure sentences without requiring a passage citation
            if _DISCLOSURE_RE.search(clean_sent):
                kept_disclosure_sentences.append(ensure_terminal_punctuation(clean_sent))
                continue

            raw_indices = extract_citation_indices(sent)
            valid_indices = [i for i in dict.fromkeys(raw_indices) if 1 <= i <= num_passages]

            if valid_indices:
                cited_texts = [passage_texts[i - 1] for i in valid_indices]
                scores = [max(0.0, min(1.0, float(s))) for s in reranker.score(clean_sent, cited_texts)]
                best_attr = max(scores) if scores else 0.0
                # Filter out cited passages that themselves have very low query relevance
                best_source_score = max(passage_scores[i - 1] for i in valid_indices)
                out_sent = ensure_terminal_punctuation(sent)
            else:
                # Sentence omitted [n]: check all passages and attach best citation if supported
                all_scores = [max(0.0, min(1.0, float(s))) for s in reranker.score(clean_sent, passage_texts)]
                best_pos = max(range(len(all_scores)), key=lambda i: all_scores[i])
                best_attr = all_scores[best_pos]
                best_source_score = passage_scores[best_pos]
                valid_indices = [best_pos + 1]
                out_sent = ensure_terminal_punctuation(f"{clean_sent} [{best_pos + 1}]")

            # A sentence is supported only when both sentence-to-passage attribution AND
            # the cited passage's query relevance clear their floors.
            source_is_relevant = best_source_score >= self.config.crag_ambiguous_threshold
            supported = (
                best_attr >= self.config.attribution_support_threshold and source_is_relevant
            )

            dropped = (not supported) and self.config.drop_unsupported_sentences
            checks.append(
                SentenceCheck(
                    sentence=out_sent,
                    cited_indices=tuple(valid_indices),
                    score=round(best_attr, 4),
                    supported=supported,
                    dropped=dropped,
                )
            )

            if dropped:
                dropped_count += 1
                continue

            kept_sentences.append(out_sent)
            kept_scores.append(round(best_attr, 4))
            cited_source_scores.append(best_source_score)

        # If every factual sentence was dropped, abstain
        if not kept_sentences:
            return AttributionResult(
                answer=abstain_message(lang),
                citations=(),
                sentence_attribution=(),
                evidence_level="abstain",
                abstained=True,
                dropped_count=dropped_count,
                checks=tuple(checks),
            )

        combined_parts = [*kept_sentences, *kept_disclosure_sentences]
        raw_joined = " ".join(combined_parts)
        raw_citations = [
            _build_citation_dict(i + 1, p, passage_scores[i])
            for i, p in enumerate(passages)
        ]
        compacted_answer, compacted_citations = renumber_citations_compact(raw_joined, raw_citations)

        if not compacted_citations:
            return AttributionResult(
                answer=abstain_message(lang),
                citations=(),
                sentence_attribution=(),
                evidence_level="abstain",
                abstained=True,
                dropped_count=dropped_count,
                checks=tuple(checks),
            )

        # Calibrate evidence_level strictly: NEVER "high" when sources are wrong, partial, or weak
        mean_attr = sum(kept_scores) / len(kept_scores)
        all_supported = all(c.supported for c in checks if not c.dropped)
        all_subqueries_covered = all(crag_decision.sub_query_coverage.values())
        min_source_score = min(cited_source_scores) if cited_source_scores else 0.0
        max_source_score = max(cited_source_scores) if cited_source_scores else 0.0

        is_high = (
            crag_decision.route == "correct"
            and all_subqueries_covered
            and not has_any_conflict
            and all_supported
            and dropped_count == 0
            and mean_attr >= self.config.attribution_high_threshold
            and max_source_score >= self.config.crag_correct_threshold
            and min_source_score >= self.config.crag_correct_threshold * 0.8
        )
        evidence_level: Literal["high", "medium", "abstain"] = "high" if is_high else "medium"

        return AttributionResult(
            answer=compacted_answer,
            citations=compacted_citations,
            sentence_attribution=tuple(kept_scores),
            evidence_level=evidence_level,
            abstained=False,
            dropped_count=dropped_count,
            checks=tuple(checks),
        )
