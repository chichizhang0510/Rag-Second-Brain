"""Optional lightweight reranking stage (pluggable)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from src.retrieve.tokenize import tokenize
from src.retrieve.types import RetrievalHit


@runtime_checkable
class Reranker(Protocol):
    def rerank(self, query: str, hits: list[RetrievalHit], *, top_k: int) -> list[RetrievalHit]:
        """Reorder hits; return at most top_k."""


class LexicalOverlapReranker:
    """Blend fused score with Jaccard overlap of query/document tokens."""

    def __init__(self, *, alpha: float = 0.7) -> None:
        if not 0.0 <= alpha <= 1.0:
            raise ValueError("alpha must be in [0, 1]")
        self.alpha = alpha

    def rerank(self, query: str, hits: list[RetrievalHit], *, top_k: int) -> list[RetrievalHit]:
        if top_k <= 0 or not hits:
            return []
        q_toks = set(tokenize(query))
        scored: list[tuple[float, RetrievalHit]] = []
        for hit in hits:
            d_toks = set(tokenize(hit.text))
            if not q_toks or not d_toks:
                overlap = 0.0
            else:
                overlap = len(q_toks & d_toks) / len(q_toks | d_toks)
            blended = self.alpha * hit.score + (1.0 - self.alpha) * overlap
            scored.append((blended, hit))
        scored.sort(key=lambda x: x[0], reverse=True)
        out: list[RetrievalHit] = []
        for blended, hit in scored[:top_k]:
            out.append(
                RetrievalHit(
                    chunk_id=hit.chunk_id,
                    source=hit.source,
                    heading=hit.heading,
                    heading_path=hit.heading_path,
                    text=hit.text,
                    score=float(blended),
                    start_line=hit.start_line,
                    end_line=hit.end_line,
                    channels=hit.channels + ("rerank",),
                    file_type=hit.file_type,
                    tags=hit.tags,
                    page=hit.page,
                    rel_path=hit.rel_path,
                )
            )
        return out
