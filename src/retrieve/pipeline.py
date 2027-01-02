"""Retrieval pipeline: BM25, dense, hybrid (RRF), metadata filtering, and reranking."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np

from src.embeddings.protocol import EmbeddingProvider
from src.index.corpus import ChunkIndex
from src.retrieve.bm25_retriever import BM25Retriever
from src.retrieve.cross_encoder import CrossEncoderReranker
from src.retrieve.dense_retriever import DenseRetriever
from src.retrieve.fusion import reciprocal_rank_fusion
from src.retrieve.rerank import LexicalOverlapReranker, Reranker
from src.retrieve.types import RetrievalConfig, RetrievalFilter, RetrievalHit


def _apply_filter(index: ChunkIndex, filt: RetrievalFilter | None) -> ChunkIndex:
    if filt is None or filt.is_empty():
        return index
    keep_indices = [i for i, c in enumerate(index.chunks) if filt.matches(c)]
    filtered_chunks = [index.chunks[i] for i in keep_indices]
    filtered_vectors = None
    if index.vectors is not None:
        if keep_indices:
            filtered_vectors = index.vectors[np.asarray(keep_indices, dtype=np.int64)]
        else:
            filtered_vectors = np.zeros((0, index.vectors.shape[1]), dtype=index.vectors.dtype)
    return ChunkIndex(
        chunks=filtered_chunks,
        vectors=filtered_vectors,
        embedding_provider=index.embedding_provider,
    )


def retrieve_from_index(
    query: str,
    index: ChunkIndex,
    config: RetrievalConfig | None = None,
    *,
    embedding_provider: EmbeddingProvider | None = None,
    reranker: Reranker | None = None,
) -> list[RetrievalHit]:
    """Run retrieval over a pre-built ChunkIndex with optional filtering and reranking."""
    cfg = config or RetrievalConfig()
    active_index = _apply_filter(index, cfg.filter)
    if len(active_index) == 0:
        return []

    mode = cfg.mode.lower()
    pool_k = max(cfg.top_k, cfg.fusion_k) if (mode == "hybrid" or cfg.enable_rerank) else cfg.top_k

    if mode == "bm25":
        bm25_cfg = replace(cfg, top_k=pool_k)
        hits = BM25Retriever(active_index.chunks, bm25_cfg).retrieve(query)
    elif mode == "dense":
        if embedding_provider is not None:
            provider = embedding_provider
        elif active_index.embedding_provider is not None:
            provider = active_index.embedding_provider
        else:
            from src.embeddings.hash_provider import HashEmbeddingProvider
            provider = HashEmbeddingProvider()
        vectors = active_index.ensure_vectors(
            provider,
            include_heading=cfg.include_heading_in_index_text,
        )
        dense_cfg = replace(cfg, top_k=pool_k)
        hits = DenseRetriever(
            active_index.chunks,
            provider,
            vectors=vectors,
            config=dense_cfg,
        ).retrieve(query)
    elif mode == "hybrid":
        if embedding_provider is not None:
            provider = embedding_provider
        elif active_index.embedding_provider is not None:
            provider = active_index.embedding_provider
        else:
            from src.embeddings.hash_provider import HashEmbeddingProvider
            provider = HashEmbeddingProvider()
        vectors = active_index.ensure_vectors(
            provider,
            include_heading=cfg.include_heading_in_index_text,
        )
        bm25_cfg = replace(cfg, top_k=pool_k)
        dense_cfg = replace(cfg, top_k=pool_k)
        bm25_hits = BM25Retriever(active_index.chunks, bm25_cfg).retrieve(query)
        dense_hits = DenseRetriever(
            active_index.chunks,
            provider,
            vectors=vectors,
            config=dense_cfg,
        ).retrieve(query)
        hits = reciprocal_rank_fusion(
            [bm25_hits, dense_hits],
            rrf_k=cfg.rrf_k,
            top_k=pool_k if cfg.enable_rerank else cfg.top_k,
        )
    else:
        raise ValueError(f"Unknown retrieval mode: {cfg.mode!r}")

    if cfg.enable_rerank and hits:
        if reranker is not None:
            active_reranker: Reranker = reranker
        elif cfg.rerank_backend.lower() == "cross-encoder":
            active_reranker = CrossEncoderReranker(model_name=cfg.rerank_model)
        else:
            active_reranker = LexicalOverlapReranker()
        hits = active_reranker.rerank(query, hits, top_k=cfg.top_k)
    else:
        hits = hits[: cfg.top_k]

    return hits


def retrieve_chunks(
    query: str,
    kb_dir: Path,
    config: RetrievalConfig | None = None,
    *,
    embedding_provider: EmbeddingProvider | None = None,
    reranker: Reranker | None = None,
) -> list[RetrievalHit]:
    """Convenience one-shot retrieval from a directory."""
    cfg = config or RetrievalConfig()
    index = ChunkIndex.from_directory(
        kb_dir,
        max_chunk_chars=cfg.max_chunk_chars,
        embedding_provider=embedding_provider if cfg.mode.lower() in {"dense", "hybrid"} else None,
        include_heading=cfg.include_heading_in_index_text,
    )
    return retrieve_from_index(
        query,
        index,
        cfg,
        embedding_provider=embedding_provider,
        reranker=reranker,
    )


def retrieve_from_directory(
    query: str,
    kb_dir: Path,
    config: RetrievalConfig | None = None,
    *,
    embedding_provider: EmbeddingProvider | None = None,
    reranker: Reranker | None = None,
) -> list[RetrievalHit]:
    """Convenience: build an ephemeral index from kb_dir then retrieve."""
    cfg = config or RetrievalConfig()
    provider = embedding_provider
    if provider is None and cfg.mode.lower() in {"dense", "hybrid"}:
        from src.embeddings.hash_provider import HashEmbeddingProvider
        provider = HashEmbeddingProvider()
    return retrieve_chunks(
        query,
        kb_dir,
        cfg,
        embedding_provider=provider,
        reranker=reranker,
    )
