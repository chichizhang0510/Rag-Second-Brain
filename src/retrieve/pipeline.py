"""Retrieval pipeline: BM25, dense, hybrid (RRF), metadata filtering, deduplication, and reranking."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np

from src.augment.sanitize import is_meaningful_body
from src.embeddings.protocol import EmbeddingProvider
from src.index.corpus import ChunkIndex
from src.retrieve.bm25_retriever import BM25Retriever
from src.retrieve.cross_encoder import CrossEncoderReranker
from src.retrieve.dense_retriever import DenseRetriever
from src.retrieve.fusion import reciprocal_rank_fusion
from src.retrieve.rerank import LexicalOverlapReranker, Reranker
from src.retrieve.tokenize import tokenize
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


def _deduplicate_and_prune(hits: list[RetrievalHit], *, top_k: int) -> list[RetrievalHit]:
    """Drop heading-only chunks and near-duplicate copies (Jaccard >= 0.85)."""
    if not hits:
        return []
    meaningful = [h for h in hits if is_meaningful_body(h.text)]
    # Fall back to original hits if everything in a tiny fixture is short
    pool = meaningful if meaningful else hits

    kept: list[RetrievalHit] = []
    kept_token_sets: list[set[str]] = []
    for hit in pool:
        toks = set(tokenize(hit.text))
        is_dup = False
        if toks:
            for prev_toks in kept_token_sets:
                if not prev_toks:
                    continue
                jaccard = len(toks & prev_toks) / len(toks | prev_toks)
                if jaccard >= 0.85:
                    is_dup = True
                    break
        if is_dup:
            continue
        kept.append(hit)
        kept_token_sets.append(toks)
        if len(kept) >= top_k:
            break
    return kept


def retrieve_from_index(
    query: str,
    index: ChunkIndex,
    config: RetrievalConfig | None = None,
    *,
    embedding_provider: EmbeddingProvider | None = None,
    reranker: Reranker | None = None,
) -> list[RetrievalHit]:
    """Run retrieval over a pre-built ChunkIndex with optional filtering, deduplication, and reranking."""
    cfg = config or RetrievalConfig()
    active_index = _apply_filter(index, cfg.filter)
    if len(active_index) == 0:
        return []

    mode = cfg.mode.lower()
    pool_k = max(cfg.top_k * 2, cfg.fusion_k) if (mode == "hybrid" or cfg.enable_rerank) else max(cfg.top_k * 2, cfg.top_k)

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
            top_k=pool_k,
        )
        if cfg.top_k >= 8 or cfg.enable_rerank:
            # Ensure top-3 single-channel champions (crucial for cross-lingual and compound-word queries)
            # are never evicted from the reranking pool by lower-ranked dual-channel hits.
            seen_ids = {h.chunk_id for h in hits[: cfg.top_k]}
            must_include = [h for h in (*dense_hits[:3], *bm25_hits[:3]) if h.chunk_id not in seen_ids]
            if must_include:
                dedup_must = []
                m_seen: set[str] = set()
                for h in must_include:
                    if h.chunk_id not in m_seen:
                        m_seen.add(h.chunk_id)
                        dedup_must.append(h)
                keep_base = max(1, cfg.top_k - len(dedup_must))
                hits = hits[:keep_base] + dedup_must + hits[keep_base:]
    else:
        raise ValueError(f"Unknown retrieval mode: {cfg.mode!r}")

    if cfg.enable_rerank and hits:
        hits = _deduplicate_and_prune(hits, top_k=pool_k)
        if reranker is not None:
            active_reranker: Reranker = reranker
        elif cfg.rerank_backend.lower() == "cross-encoder":
            active_reranker = CrossEncoderReranker(model_name=cfg.rerank_model)
        else:
            active_reranker = LexicalOverlapReranker()
        hits = active_reranker.rerank(query, hits, top_k=cfg.top_k)
    else:
        hits = _deduplicate_and_prune(hits, top_k=cfg.top_k)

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


def candidate_to_retrieval_hit(candidate: object) -> RetrievalHit:
    """Convert a Track B RetrievedCandidate into a legacy RetrievalHit for seamless integration."""
    from src.index.hybrid_store import RetrievedCandidate

    if not isinstance(candidate, RetrievedCandidate):
        raise TypeError(f"Expected RetrievedCandidate, got {type(candidate).__name__}")
    rec = candidate.chunk
    heading = rec.heading_path.split(">")[-1].strip() if ">" in rec.heading_path else rec.heading_path
    return RetrievalHit(
        chunk_id=rec.chunk_id,
        source=rec.rel_path,
        heading=heading,
        heading_path=rec.heading_path,
        text=rec.text,
        score=float(candidate.score),
        start_line=rec.start_line,
        end_line=rec.end_line,
        channels=candidate.channels,
        file_type=rec.file_type,
        tags=rec.tags,
        page=rec.page_number,
        rel_path=rec.rel_path,
    )


def retrieve_from_hybrid_store(
    query: str,
    store: object,
    config: RetrievalConfig | None = None,
    *,
    reranker: CrossEncoderReranker | None = None,
    filters: dict[str, object] | None = None,
) -> list[RetrievalHit]:
    """Retrieve from a persistent SQLiteHybridIndexStore behind the v2 flag."""
    from typing import Literal

    from src.index.hybrid_store import SQLiteHybridIndexStore

    if not isinstance(store, SQLiteHybridIndexStore):
        raise TypeError(f"Expected SQLiteHybridIndexStore, got {type(store).__name__}")
    cfg = config or RetrievalConfig()
    raw_mode = cfg.mode.lower()
    mode: Literal["hybrid", "dense", "bm25"] = (
        raw_mode if raw_mode in {"hybrid", "dense", "bm25"} else "hybrid"  # type: ignore[assignment]
    )
    merged_filters: dict[str, object] = dict(filters or {})
    if cfg.filter is not None and not cfg.filter.is_empty():
        if cfg.filter.source_contains:
            merged_filters.setdefault("source_contains", cfg.filter.source_contains)
        if cfg.filter.file_types:
            merged_filters.setdefault("file_types", list(cfg.filter.file_types))
        if cfg.filter.heading_contains:
            merged_filters.setdefault("heading_contains", cfg.filter.heading_contains)
        if cfg.filter.tags:
            merged_filters.setdefault("tags", list(cfg.filter.tags))

    pool_k = max(cfg.top_k, min(16, cfg.fusion_k)) if cfg.enable_rerank else cfg.top_k
    candidates = store.search_hybrid(
        query,
        top_k=pool_k,
        filters=merged_filters or None,
        mode=mode,
    )
    if cfg.enable_rerank and candidates:
        active_reranker = reranker or CrossEncoderReranker(model_name=cfg.rerank_model)
        candidates = active_reranker.rerank_candidates(query, candidates, top_k=cfg.top_k)
    else:
        candidates = candidates[: cfg.top_k]
    return [candidate_to_retrieval_hit(c) for c in candidates]
