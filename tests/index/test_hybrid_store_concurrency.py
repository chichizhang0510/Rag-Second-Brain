"""Concurrency and atomic hot-swap tests for SQLiteHybridIndexStore."""

from __future__ import annotations

import threading
from pathlib import Path

from src.embeddings.hash_provider import HashEmbeddingProvider
from src.index.hybrid_store import SQLiteHybridIndexStore


def test_concurrent_queries_during_reindex_and_force_rebuild(tmp_path: Path) -> None:
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    (kb_dir / "raft.md").write_text(
        "# Raft Consensus\n\nRaft elects a leader via randomized election timeouts and majority votes.\n",
        encoding="utf-8",
    )
    (kb_dir / "kv.md").write_text(
        "# KV Cache\n\nKV Cache avoids recomputing past attention keys and values during autoregressive decoding.\n",
        encoding="utf-8",
    )

    store = SQLiteHybridIndexStore(
        tmp_path / "idx",
        HashEmbeddingProvider(dim=64),
        use_sparse=False,
    )
    stats = store.sync_detailed(kb_dir)
    assert stats.total_files == 2
    assert stats.total_chunks >= 2
    assert store.exists()
    assert len(store) == stats.total_chunks

    errors: list[BaseException] = []
    stop_event = threading.Event()
    query_count = 0
    count_lock = threading.Lock()

    def reader() -> None:
        nonlocal query_count
        while not stop_event.is_set():
            try:
                hits = store.search_hybrid("Raft leader election timeout", top_k=3, mode="hybrid")
                assert len(hits) >= 1
                with count_lock:
                    query_count += 1
            except BaseException as exc:
                errors.append(exc)
                return

    def writer() -> None:
        try:
            for i in range(4):
                (kb_dir / f"extra_{i}.md").write_text(
                    f"# Note {i}\n\nAdditional indexed note number {i} about distributed systems.\n",
                    encoding="utf-8",
                )
                store.sync_detailed(kb_dir, force_rebuild=(i % 2 == 1))
        except BaseException as exc:
            errors.append(exc)

    readers = [threading.Thread(target=reader) for _ in range(4)]
    w = threading.Thread(target=writer)
    for r in readers:
        r.start()
    w.start()
    w.join()
    stop_event.set()
    for r in readers:
        r.join()

    assert not errors, f"Concurrent access raised errors: {errors}"
    assert query_count > 0
    assert len(store.list_documents()) == 6
    assert not store.check_staleness(kb_dir).is_stale

