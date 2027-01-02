"""ONNX Cross-Encoder reranker backed by fastembed."""

from __future__ import annotations

from functools import lru_cache

from src.retrieve.types import RetrievalHit

DEFAULT_RERANK_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"


@lru_cache(maxsize=4)
def _load_cross_encoder(model_name: str, cache_dir: str | None = None):
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    if cache_dir:
        return TextCrossEncoder(model_name=model_name, cache_dir=cache_dir)
    return TextCrossEncoder(model_name=model_name)


class CrossEncoderReranker:
    """Neural cross-encoder reranker scoring (query, passage) pairs via ONNX Runtime."""

    def __init__(
        self,
        model_name: str = DEFAULT_RERANK_MODEL,
        *,
        cache_dir: str | None = None,
    ) -> None:
        self.model_name = model_name
        self.cache_dir = cache_dir
        self._model = _load_cross_encoder(model_name, cache_dir)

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
        scores = list(self._model.rerank(query, passages))
        scored: list[RetrievalHit] = []
        for hit, raw_score in zip(hits, scores, strict=True):
            channels = hit.channels if "rerank" in hit.channels else (*hit.channels, "rerank")
            scored.append(
                RetrievalHit(
                    chunk_id=hit.chunk_id,
                    source=hit.source,
                    heading=hit.heading,
                    heading_path=hit.heading_path,
                    text=hit.text,
                    score=float(raw_score),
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
