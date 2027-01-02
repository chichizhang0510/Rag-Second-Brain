"""Retrieval types, metadata filters, and pipeline configuration."""

from __future__ import annotations

from dataclasses import dataclass

from src.chunking.types import Chunk


@dataclass(frozen=True)
class RetrievalFilter:
    """Optional metadata predicates applied to candidate chunks."""

    source_contains: str | None = None
    file_types: tuple[str, ...] = ()
    heading_contains: str | None = None
    tags: tuple[str, ...] = ()

    def is_empty(self) -> bool:
        return (
            not self.source_contains
            and not self.file_types
            and not self.heading_contains
            and not self.tags
        )

    def matches(self, chunk: Chunk) -> bool:
        if self.source_contains:
            needle = self.source_contains.lower()
            if needle not in chunk.source.lower() and needle not in chunk.rel_path.lower():
                return False
        if self.file_types:
            allowed = {ft.lower().lstrip(".") for ft in self.file_types}
            if chunk.file_type.lower() not in allowed:
                return False
        if self.heading_contains:
            needle = self.heading_contains.lower()
            if needle not in chunk.heading.lower() and needle not in chunk.heading_path.lower():
                return False
        if self.tags:
            wanted = {t.lower() for t in self.tags}
            chunk_tags = {t.lower() for t in chunk.tags}
            if not wanted.intersection(chunk_tags):
                return False
        return True


@dataclass(frozen=True)
class RetrievalConfig:
    """Controls retrieval mode, candidate pool size, fusion, reranking, and filters."""

    top_k: int = 5
    min_score: float = 0.0
    include_heading_in_index_text: bool = True
    max_chunk_chars: int | None = None
    mode: str = "hybrid"  # bm25 | dense | hybrid
    fusion_k: int = 20
    rrf_k: int = 60
    enable_rerank: bool = False
    rerank_backend: str = "cross-encoder"  # cross-encoder | lexical
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    filter: RetrievalFilter | None = None


@dataclass(frozen=True)
class RetrievalHit:
    """One retrieved chunk with its relevance score and provenance channels."""

    chunk_id: str
    source: str
    heading: str
    heading_path: str
    text: str
    score: float
    start_line: int = 0
    end_line: int = 0
    channels: tuple[str, ...] = ("bm25",)
    file_type: str = "md"
    tags: tuple[str, ...] = ()
    page: int | None = None
    rel_path: str = ""
