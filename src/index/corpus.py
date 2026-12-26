"""Build-once chunk corpus with optional dense vectors."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from src.chunking.pipeline import build_chunks_from_directory
from src.chunking.types import Chunk
from src.embeddings.protocol import EmbeddingProvider


@dataclass
class ChunkIndex:
    """In-memory corpus: chunks + optional dense matrix."""

    chunks: list[Chunk]
    vectors: NDArray[np.float64] | None = None
    embedding_provider: EmbeddingProvider | None = None
    _id_to_pos: dict[str, int] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self._id_to_pos = {c.chunk_id: i for i, c in enumerate(self.chunks)}

    def __len__(self) -> int:
        return len(self.chunks)

    def get(self, chunk_id: str) -> Chunk | None:
        pos = self._id_to_pos.get(chunk_id)
        if pos is None:
            return None
        return self.chunks[pos]

    def index_text(self, chunk: Chunk, *, include_heading: bool = True) -> str:
        if include_heading:
            return f"{chunk.heading_path}\n\n{chunk.text}"
        return chunk.text

    def ensure_vectors(
        self,
        provider: EmbeddingProvider,
        *,
        include_heading: bool = True,
        force: bool = False,
    ) -> NDArray[np.float64]:
        if self.vectors is not None and not force and self.embedding_provider is provider:
            return self.vectors
        texts = [self.index_text(c, include_heading=include_heading) for c in self.chunks]
        if not texts:
            self.vectors = np.zeros((0, provider.dim), dtype=np.float64)
        else:
            self.vectors = provider.embed(texts)
        self.embedding_provider = provider
        return self.vectors

    @classmethod
    def from_directory(
        cls,
        kb_dir: Path,
        *,
        max_chunk_chars: int | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        include_heading: bool = True,
    ) -> ChunkIndex:
        chunks = build_chunks_from_directory(kb_dir, max_chunk_chars=max_chunk_chars)
        index = cls(chunks=chunks)
        if embedding_provider is not None:
            index.ensure_vectors(embedding_provider, include_heading=include_heading)
        return index
