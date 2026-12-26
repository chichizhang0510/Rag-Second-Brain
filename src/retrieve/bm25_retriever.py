"""In-memory BM25 retriever over a chunk list or ChunkIndex."""

from __future__ import annotations

from rank_bm25 import BM25Okapi

from src.chunking.types import Chunk
from src.index.corpus import ChunkIndex
from src.retrieve.tokenize import tokenize
from src.retrieve.types import RetrievalConfig, RetrievalHit


class BM25Retriever:
    """In-memory BM25 retriever over chunk list."""

    def __init__(
        self,
        chunks: list[Chunk] | ChunkIndex,
        config: RetrievalConfig | None = None,
    ) -> None:
        self.config = config or RetrievalConfig()
        if isinstance(chunks, ChunkIndex):
            self.chunks = chunks.chunks
        else:
            self.chunks = chunks

        self._index_texts = [self._build_index_text(c) for c in self.chunks]
        self._corpus_tokens = [tokenize(t) for t in self._index_texts]
        self._bm25: BM25Okapi | None
        if self._corpus_tokens:
            self._bm25 = BM25Okapi(self._corpus_tokens)
        else:
            self._bm25 = None

    def _build_index_text(self, chunk: Chunk) -> str:
        text = chunk.text
        if self.config.max_chunk_chars is not None:
            text = text[: self.config.max_chunk_chars]
        if self.config.include_heading_in_index_text:
            return f"{chunk.heading_path}\n\n{text}"
        return text

    def retrieve(self, query: str) -> list[RetrievalHit]:
        query = query.strip()
        if not query:
            return []
        if self._bm25 is None:
            return []

        top_k = max(0, self.config.top_k)
        if top_k == 0:
            return []

        q_tokens = tokenize(query)
        if not q_tokens:
            return []

        scores = self._bm25.get_scores(q_tokens)
        ranked = sorted(enumerate(scores), key=lambda x: x[1], reverse=True)

        hits: list[RetrievalHit] = []
        q_set = set(q_tokens)
        for idx, score in ranked[:top_k]:
            score_f = float(score)
            if score_f < self.config.min_score:
                continue
            # Drop zero-score docs with no query-token overlap (nonsense top-k padding).
            # Keep IDF-edge zeros that still share tokens (tiny corpora can yield score 0.0).
            if score_f == 0.0 and not q_set.intersection(self._corpus_tokens[idx]):
                continue
            c = self.chunks[idx]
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
                    channels=("bm25",),
                )
            )
        return hits
