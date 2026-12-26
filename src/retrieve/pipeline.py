"""Hybrid retrieval orchestration: BM25 + dense + RRF (+ optional rerank)."""

from __future__ import annotations

from pathlib import Path

from src.embeddings.hash_provider import HashEmbeddingProvider
from src.embeddings.protocol import EmbeddingProvider
from src.index.corpus import ChunkIndex
from src.retrieve.bm25_retriever import BM25Retriever
from src.retrieve.dense_retriever import DenseRetriever
from src.retrieve.fusion import reciprocal_rank_fusion
from src.retrieve.rerank import LexicalOverlapReranker, Reranker
from src.retrieve.types import RetrievalConfig, RetrievalHit


def _candidate_k(config: RetrievalConfig) -> int:
    return max(config.fusion_k, config.top_k)


def retrieve_from_index(
    query: str,
    index: ChunkIndex,
    config: RetrievalConfig | None = None,
    *,
    embedding_provider: EmbeddingProvider | None = None,
    reranker: Reranker | None = None,
) -> list[RetrievalHit]:
    """Retrieve over a pre-built ChunkIndex (preferred hot path)."""
    config = config or RetrievalConfig()
    mode = (config.mode or "hybrid").lower()
    if mode not in {"bm25", "dense", "hybrid"}:
        raise ValueError(f"unsupported retriever mode: {mode}")

    cand_cfg = RetrievalConfig(
        top_k=_candidate_k(config),
        min_score=config.min_score,
        max_chunk_chars=config.max_chunk_chars,
        include_heading_in_index_text=config.include_heading_in_index_text,
        mode=mode,
        fusion_k=config.fusion_k,
        rrf_k=config.rrf_k,
        enable_rerank=config.enable_rerank,
    )

    lists: list[list[RetrievalHit]] = []

    if mode in {"bm25", "hybrid"}:
        sparse = BM25Retriever(index, cand_cfg)
        lists.append(sparse.retrieve(query))

    if mode in {"dense", "hybrid"}:
        provider = embedding_provider or index.embedding_provider or HashEmbeddingProvider()
        dense = DenseRetriever(index, provider, cand_cfg)
        lists.append(dense.retrieve(query))

    if mode == "bm25":
        hits = lists[0][: config.top_k]
    elif mode == "dense":
        hits = lists[0][: config.top_k]
    else:
        hits = reciprocal_rank_fusion(lists, rrf_k=config.rrf_k, top_k=config.top_k)

    if config.enable_rerank:
        rr = reranker or LexicalOverlapReranker()
        hits = rr.rerank(query, hits, top_k=config.top_k)

    return hits


def retrieve_from_directory(
    query: str,
    kb_dir: Path,
    config: RetrievalConfig | None = None,
    *,
    embedding_provider: EmbeddingProvider | None = None,
    reranker: Reranker | None = None,
) -> list[RetrievalHit]:
    """Convenience: build an ephemeral index then retrieve."""
    config = config or RetrievalConfig()
    provider = embedding_provider
    if provider is None and (config.mode or "hybrid").lower() in {"dense", "hybrid"}:
        provider = HashEmbeddingProvider()
    index = ChunkIndex.from_directory(
        kb_dir,
        max_chunk_chars=config.max_chunk_chars,
        embedding_provider=provider if (config.mode or "hybrid").lower() != "bm25" else None,
        include_heading=config.include_heading_in_index_text,
    )
    return retrieve_from_index(
        query,
        index,
        config,
        embedding_provider=provider,
        reranker=reranker,
    )
