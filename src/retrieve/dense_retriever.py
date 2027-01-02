"""Dense cosine-similarity retriever over L2-normalized embedding matrices."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
from numpy.typing import NDArray

from src.chunking.types import Chunk
from src.embeddings.protocol import EmbeddingProvider
from src.retrieve.types import RetrievalConfig, RetrievalHit

if TYPE_CHECKING:
    from src.index.corpus import ChunkIndex


class DenseRetriever:
    """Exact cosine-similarity retriever over normalized chunk embeddings."""

    def __init__(
        self,
        chunks_or_index: list[Chunk] | ChunkIndex,
        provider: EmbeddingProvider,
        config: RetrievalConfig | None = None,
        *,
        vectors: NDArray[np.float64] | None = None,
    ) -> None:
        self.provider = provider
        self.config = config or RetrievalConfig()
        if hasattr(chunks_or_index, "chunks") and hasattr(chunks_or_index, "ensure_vectors"):
            idx = chunks_or_index
            self.chunks: list[Chunk] = list(idx.chunks)
            self._vectors: NDArray[np.float64] = (
                vectors
                if vectors is not None
                else idx.ensure_vectors(
                    provider,
                    include_heading=self.config.include_heading_in_index_text,
                )
            )
        else:
            self.chunks = list(chunks_or_index)
            if vectors is not None:
                self._vectors = vectors
            else:
                texts = [self._index_text(c) for c in self.chunks]
                self._vectors = (
                    provider.embed(texts)
                    if texts
                    else np.zeros((0, provider.dim), dtype=np.float64)
                )

    def _index_text(self, chunk: Chunk) -> str:
        text = chunk.text
        if self.config.max_chunk_chars is not None:
            text = text[: self.config.max_chunk_chars]
        if self.config.include_heading_in_index_text:
            return f"{chunk.heading_path}\n\n{text}"
        return text

    def retrieve(self, query: str) -> list[RetrievalHit]:
        query = query.strip()
        if not query or len(self.chunks) == 0:
            return []
        top_k = max(0, self.config.top_k)
        if top_k == 0:
            return []

        q_vec = self.provider.embed([query])[0]
        scores = self._vectors @ q_vec
        ranked = np.argsort(-scores)

        hits: list[RetrievalHit] = []
        for idx in ranked[:top_k]:
            score_f = float(scores[int(idx)])
            if score_f < self.config.min_score:
                continue
            c = self.chunks[int(idx)]
            hits.append(
                RetrievalHit(
                    chunk_id=c.chunk_id,
                    source=c.source,
                    heading=c.heading,
                    heading_path=c.heading_path,
                    text=c.text,
                    score=score_f,
                    start_line=c.start_line,
                    end_line=c.end_line,
                    channels=("dense",),
                    file_type=c.file_type,
                    tags=c.tags,
                    page=c.page,
                    rel_path=c.rel_path,
                )
            )
        return hits
