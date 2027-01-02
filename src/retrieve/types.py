"""Retrieval contracts: hits and config knobs."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RetrievalHit:
    """A scored retrieval result mapped from a chunk."""

    chunk_id: str
    source: str
    heading: str
    heading_path: str
    text: str
    score: float
    start_line: int = 0
    end_line: int = 0
    channels: tuple[str, ...] = ()


@dataclass(frozen=True)
class RetrievalConfig:
    """Config knobs for retrieval behavior."""

    top_k: int = 5
    # BM25 IDF can be negative on tiny corpora; do not drop by default.
    min_score: float = float("-inf")
    max_chunk_chars: int | None = None
    include_heading_in_index_text: bool = True
    mode: str = "hybrid"  # bm25 | dense | hybrid
    fusion_k: int = 20
    rrf_k: int = 60
    enable_rerank: bool = False
