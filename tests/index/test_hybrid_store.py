"""Unit tests for SQLiteHybridIndexStore (SQLite WAL + FTS5 EN/CJK + usearch HNSW + RRF)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from src.contracts import ChunkRecord
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.index.hybrid_store import SQLiteHybridIndexStore, tokenize_for_fts5
from src.retrieve.pipeline import retrieve_from_hybrid_store
from src.retrieve.types import RetrievalConfig


def _make_record(
    chunk_id: str,
    parent_id: str,
    rel_path: str,
    heading_path: str,
    text: str,
    *,
    parent_text: str | None = None,
    file_type: str = "md",
    content_kind: str = "prose",
    tags: tuple[str, ...] = (),
) -> ChunkRecord:
    return ChunkRecord(
        chunk_id=chunk_id,
        parent_id=parent_id,
        rel_path=rel_path,
        file_type=file_type,  # type: ignore[arg-type]
        heading_path=heading_path,
        contextual_header=f"{rel_path} > {heading_path}",
        text=text,
        parent_text=parent_text or f"FULL PARENT: {text}",
        sibling_headings=("Section A", "Section B"),
        content_kind=content_kind,  # type: ignore[arg-type]
        page_number=None,
        start_line=1,
        end_line=20,
        tags=tags,
    )


def _sample_records() -> list[ChunkRecord]:
    return [
        _make_record(
            "doc1:0:0",
            "doc1:0",
            "os.md",
            "Linux > I/O Multiplexing > epoll",
            "epoll uses an in-kernel red-black tree and ready list for O(1) event notification.",
            parent_text="Linux I/O Multiplexing full parent explaining epoll, poll, and select.",
            tags=("systems", "linux"),
        ),
        _make_record(
            "doc1:0:1",
            "doc1:0",
            "os.md",
            "Linux > I/O Multiplexing > select",
            "select scans all file descriptors in O(n) time and is limited by FD_SETSIZE.",
            parent_text="Linux I/O Multiplexing full parent explaining epoll, poll, and select.",
            tags=("systems", "linux"),
        ),
        _make_record(
            "doc2:0:0",
            "doc2:0",
            "algo_zh.md",
            "算法 > 动态规划",
            "动态规划需要满足最优子结构和重叠子问题两个核心条件，常用于最短路径与背包问题。",
            parent_text="算法完整父块：动态规划需要满足最优子结构和重叠子问题两个核心条件。",
            tags=("algorithms", "zh"),
        ),
        _make_record(
            "doc3:0:0",
            "doc3:0",
            "db.pdf",
            "Storage > B-Tree Index",
            "B-Tree keeps keys sorted on disk pages for efficient range scans.",
            file_type="pdf",
            content_kind="table",
            tags=("databases",),
        ),
    ]


def test_tokenize_for_fts5_en_and_cjk_bigrams() -> None:
    toks = tokenize_for_fts5("Java HashMap 动态规划 O(1)")
    parts = toks.split()
    assert "java" in parts
    assert "hashmap" in parts
    assert "hash" in parts
    assert "map" in parts
    # CJK bigrams for 动态规划 -> 动态, 态规, 规划
    assert "动态" in parts
    assert "态规" in parts
    assert "规划" in parts


def test_wal_mode_persistence_and_modes(tmp_path: Path) -> None:
    idx_dir = tmp_path / "hybrid_idx"
    prov = HashEmbeddingProvider(dim=128)
    store = SQLiteHybridIndexStore(idx_dir, prov, rrf_k=60)
    stats = store.upsert_chunks(_sample_records())
    assert stats["added"] == 3
    assert stats["total_chunks"] == 4
    assert stats["embedded_chunks"] == 4
    v1 = store.index_version
    assert len(v1) == 16

    # Verify SQLite WAL mode is enabled
    with sqlite3.connect(str(store.db_path)) as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

    # Reopen from disk in a brand-new instance (zero BM25 or vector rebuild)
    reopened = SQLiteHybridIndexStore(idx_dir, prov, rrf_k=60)
    assert reopened.index_version == v1

    # Hybrid mode (EN)
    en_hits = reopened.search_hybrid("epoll red-black tree", top_k=3, mode="hybrid")
    assert en_hits
    assert en_hits[0].chunk.chunk_id == "doc1:0:0"
    assert "dense" in en_hits[0].channels or "bm25" in en_hits[0].channels
    assert en_hits[0].rank == 1

    # BM25 mode (CJK bigrams)
    zh_hits = reopened.search_hybrid("动态规划 最优子结构", top_k=3, mode="bm25")
    assert zh_hits
    assert zh_hits[0].chunk.chunk_id == "doc2:0:0"
    assert zh_hits[0].channels == ("bm25",)
    assert zh_hits[0].bm25_score is not None and zh_hits[0].bm25_score > 0.0

    # Dense mode
    dense_hits = reopened.search_hybrid("B-Tree sorted disk pages", top_k=3, mode="dense")
    assert dense_hits
    assert dense_hits[0].channels == ("dense",)
    assert dense_hits[0].dense_score is not None


def test_get_parent_and_metadata_filters(tmp_path: Path) -> None:
    store = SQLiteHybridIndexStore(tmp_path / "idx", HashEmbeddingProvider(dim=64))
    store.upsert_chunks(_sample_records())

    parent = store.get_parent("doc1:0")
    assert parent is not None
    assert parent.chunk_id == "doc1:0"
    assert "full parent explaining epoll" in parent.text
    assert parent.parent_text == parent.text
    assert store.get_parent("missing:99") is None

    # Filter by file_type
    pdf_hits = store.search_hybrid("disk pages epoll", top_k=5, filters={"file_type": "pdf"}, mode="hybrid")
    assert len(pdf_hits) == 1
    assert pdf_hits[0].chunk.rel_path == "db.pdf"

    # Filter by tags & content_kind
    tag_hits = store.search_hybrid("动态规划 epoll", top_k=5, filters={"tags": ["zh"]}, mode="hybrid")
    assert len(tag_hits) == 1
    assert tag_hits[0].chunk.chunk_id == "doc2:0:0"

    kind_hits = store.search_hybrid("B-Tree", top_k=5, filters={"content_kind": "table"}, mode="hybrid")
    assert len(kind_hits) == 1
    assert kind_hits[0].chunk.chunk_id == "doc3:0:0"


def test_sha256_incremental_sync_and_version_stamp(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    f1 = kb / "a.md"
    f2 = kb / "b.md"
    f1.write_text("# Alpha\n\nRaft consensus elects a leader using term numbers.\n", encoding="utf-8")
    f2.write_text("# Beta\n\nPaxos achieves consensus across asynchronous nodes.\n", encoding="utf-8")

    store = SQLiteHybridIndexStore(tmp_path / "idx", HashEmbeddingProvider(dim=64))
    st1 = store.sync(str(kb))
    assert st1["added"] == 2
    assert st1["updated"] == 0
    assert st1["unchanged"] == 0
    v1 = store.index_version

    # Second sync with no changes -> 0 embedded chunks, identical index_version
    st2 = store.sync(str(kb))
    assert st2["added"] == 0
    assert st2["unchanged"] == 2
    assert st2["embedded_chunks"] == 0
    assert store.index_version == v1

    # Modify f1 and delete f2 -> 1 updated, 1 removed, new index_version
    f1.write_text("# Alpha\n\nRaft consensus uses heartbeats and log replication.\n", encoding="utf-8")
    f2.unlink()
    st3 = store.sync(str(kb))
    assert st3["updated"] == 1
    assert st3["removed"] == 1
    assert st3["total_files"] == 1
    assert store.index_version != v1

    hits = store.search_hybrid("heartbeats log replication", top_k=5, mode="hybrid")
    assert hits and hits[0].chunk.rel_path == "a.md"
    # Deleted file should no longer appear
    paxos_hits = store.search_hybrid("Paxos", top_k=5, mode="bm25")
    assert paxos_hits == []


def test_sparse_channel_rrf_fusion(tmp_path: Path) -> None:
    class _SparseHashProvider(HashEmbeddingProvider):
        def embed_sparse(self, texts: list[str]) -> list[dict[int, float]]:
            return [{abs(hash(w)) % 1000: 1.0 for w in t.lower().split()} for t in texts]

        def embed_dense_and_sparse(self, texts: list[str]):
            return self.embed(texts), self.embed_sparse(texts)

    store = SQLiteHybridIndexStore(tmp_path / "idx", _SparseHashProvider(dim=64), use_sparse=True)
    store.upsert_chunks(_sample_records())
    hits = store.search_hybrid("epoll ready list", top_k=3, mode="hybrid")
    assert hits
    assert "sparse" in hits[0].channels
    assert hits[0].sparse_score is not None and hits[0].sparse_score > 0.0


def test_retrieve_from_hybrid_store_bridge(tmp_path: Path) -> None:
    store = SQLiteHybridIndexStore(tmp_path / "idx", HashEmbeddingProvider(dim=64))
    store.upsert_chunks(_sample_records())
    hits = retrieve_from_hybrid_store(
        "epoll red-black tree",
        store,
        RetrievalConfig(top_k=2, mode="hybrid", enable_rerank=False),
    )
    assert len(hits) <= 2
    assert hits[0].chunk_id == "doc1:0:0"
    assert hits[0].rel_path == "os.md"
