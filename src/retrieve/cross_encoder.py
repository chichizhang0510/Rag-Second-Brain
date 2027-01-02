"""Multilingual ONNX Cross-Encoder reranker backed by fastembed."""

from __future__ import annotations

import math
import os
from functools import lru_cache

from src.retrieve.types import RetrievalHit

DEFAULT_RERANK_MODEL = "BAAI/bge-reranker-v2-m3-int8"


def sigmoid(logit: float) -> float:
    clamped = max(-20.0, min(20.0, float(logit)))
    return 1.0 / (1.0 + math.exp(-clamped))


@lru_cache(maxsize=2)
def _load_cross_encoder(model_name: str, cache_dir: str | None = None):
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    threads = min(4, max(1, os.cpu_count() or 2))
    kwargs: dict[str, object] = {"model_name": model_name, "threads": threads}
    if cache_dir:
        kwargs["cache_dir"] = cache_dir
    return TextCrossEncoder(**kwargs)  # type: ignore[arg-type]


class CrossEncoderReranker:
    """Lazy-loaded multilingual cross-encoder scoring (query, text) pairs via ONNX Runtime."""

    def __init__(
        self,
        model_name: str = DEFAULT_RERANK_MODEL,
        *,
        cache_dir: str | None = None,
    ) -> None:
        self.model_name = model_name
        self.cache_dir = cache_dir
        self._model = None

    def _ensure_model(self):
        if self._model is None:
            self._model = _load_cross_encoder(self.model_name, self.cache_dir)
        return self._model

    def score_pairs(self, query: str, texts: list[str]) -> list[float]:
        """Return calibrated sigmoid relevance probabilities in [0.0, 1.0] for each text."""
        if not texts:
            return []
        model = self._ensure_model()
        raw_scores = list(model.rerank(query, texts))
        return [sigmoid(float(s)) for s in raw_scores]

    def rerank(
        self,
        query: str,
        hits: list[RetrievalHit],
        *,
        top_k: int | None = None,
    ) -> list[RetrievalHit]:
        if not hits:
            return []
        passages = [f"{h.heading_path}\n{h.text[:1500]}" for h in hits]
        probs = self.score_pairs(query, passages)
        scored: list[RetrievalHit] = []
        for hit, prob in zip(hits, probs, strict=True):
            channels = hit.channels if "rerank" in hit.channels else (*hit.channels, "rerank")
            scored.append(
                RetrievalHit(
                    chunk_id=hit.chunk_id,
                    source=hit.source,
                    heading=hit.heading,
                    heading_path=hit.heading_path,
                    text=hit.text,
                    score=float(prob),
                    start_line=hit.start_line,
                    end_line=hit.end_line,
                    channels=channels,
                    file_type=hit.file_type,
                    tags=hit.tags,
                    page=hit.page,
                    rel_path=hit.rel_path,
                )
            )
        scored.sort(key=lambda h: h.score, reverse=True)
        return scored[:top_k] if top_k is not None else scored
