"""Dense cosine retriever over a ChunkIndex."""

from __future__ import annotations

import numpy as np

from src.embeddings.protocol import EmbeddingProvider
from src.index.corpus import ChunkIndex
from src.retrieve.types import RetrievalConfig, RetrievalHit


class DenseRetriever:
    """Cosine similarity search using precomputed (or on-demand) vectors."""

    def __init__(
        self,
        index: ChunkIndex,
        provider: EmbeddingProvider,
        config: RetrievalConfig | None = None,
    ) -> None:
        self.index = index
        self.provider = provider
        self.config = config or RetrievalConfig()
        self.index.ensure_vectors(
            provider,
            include_heading=self.config.include_heading_in_index_text,
        )

    def retrieve(self, query: str) -> list[RetrievalHit]:
        query = query.strip()
        if not query or not self.index.chunks:
            return []
        top_k = max(0, self.config.top_k)
        if top_k == 0:
            return []

        vectors = self.index.vectors
        assert vectors is not None
        if vectors.shape[0] == 0:
            return []

        q = self.provider.embed([query])[0]
        scores = vectors @ q  # cosine because rows are L2-normalized
        ranked = np.argsort(-scores)

        hits: list[RetrievalHit] = []
        for idx in ranked[:top_k]:
            score = float(scores[int(idx)])
            if score < self.config.min_score:
                continue
            chunk = self.index.chunks[int(idx)]
            hits.append(
                RetrievalHit(
                    chunk_id=chunk.chunk_id,
                    source=chunk.source,
                    heading=chunk.heading,
                    heading_path=chunk.heading_path,
                    text=chunk.text,
                    score=score,
                    start_line=chunk.start_line,
                    end_line=chunk.end_line,
                    channels=("dense",),
                )
            )
        return hits
