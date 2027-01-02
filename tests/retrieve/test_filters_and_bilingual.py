"""Tests for metadata filtering, CJK bigram tokenization, and RRF channel merging."""

from __future__ import annotations

from src.chunking.types import Chunk
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.index.corpus import ChunkIndex
from src.retrieve.pipeline import retrieve_from_index
from src.retrieve.tokenize import tokenize
from src.retrieve.types import RetrievalConfig, RetrievalFilter


def test_cjk_bigram_tokenization() -> None:
    toks = tokenize("拓扑排序和PagedAttention")
    assert "拓" in toks
    assert "拓扑" in toks
    assert "排序" in toks
    assert "pagedattention" in toks


def test_metadata_filters_and_rrf_channel_merge() -> None:
    chunks = [
        Chunk("c1", "algo.md", "Dijkstra", "algo.md > Dijkstra", "shortest path graph weights", 1, 2, file_type="md", tags=("algorithms",)),
        Chunk("c2", "sec.pdf", "Page 1", "sec.pdf > Page 1", "OAuth PKCE shortest token path", 1, 1, file_type="pdf", tags=("security",), page=1),
        Chunk("c3", "sec.pdf", "Page 2", "sec.pdf > Page 2", "Argon2id bcrypt password hashing salt", 2, 2, file_type="pdf", tags=("security",), page=2),
    ]
    prov = HashEmbeddingProvider(dim=64)
    idx = ChunkIndex(chunks=chunks)
    idx.ensure_vectors(prov)

    # Filter to PDF only
    pdf_hits = retrieve_from_index(
        "shortest path",
        idx,
        RetrievalConfig(top_k=5, mode="hybrid", filter=RetrievalFilter(file_types=("pdf",))),
        embedding_provider=prov,
    )
    assert len(pdf_hits) == 2
    assert all(h.file_type == "pdf" for h in pdf_hits)
    assert pdf_hits[0].chunk_id == "c2"
    assert set(pdf_hits[0].channels) == {"bm25", "dense"}

    # Filter by tag
    tag_hits = retrieve_from_index(
        "shortest path",
        idx,
        RetrievalConfig(top_k=5, mode="hybrid", filter=RetrievalFilter(tags=("algorithms",))),
        embedding_provider=prov,
    )
    assert len(tag_hits) == 1
    assert tag_hits[0].chunk_id == "c1"
