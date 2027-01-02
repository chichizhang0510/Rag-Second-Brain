"""Tests for persistent incremental SQLite + NumPy index store."""

from __future__ import annotations

from pathlib import Path

from src.embeddings.hash_provider import HashEmbeddingProvider
from src.index.store import PersistentIndexStore


def test_incremental_sync_skips_unchanged_and_updates_modified(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    f1 = kb / "a.md"
    f2 = kb / "b.md"
    f1.write_text("# Alpha\n\nAlpha content about graphs.\n", encoding="utf-8")
    f2.write_text("# Beta\n\nBeta content about queues.\n", encoding="utf-8")

    store = PersistentIndexStore(tmp_path / ".rag_index")
    prov = HashEmbeddingProvider(dim=64)

    # 1. Cold sync
    s1 = store.sync_directory(kb, embedding_provider=prov, embedding_model_id="hash:64")
    assert s1.added_files == 2
    assert s1.unchanged_files == 0
    assert s1.embedded_chunks == s1.total_chunks

    # 2. Warm no-op sync -> zero re-embedding
    s2 = store.sync_directory(kb, embedding_provider=prov, embedding_model_id="hash:64")
    assert s2.added_files == 0
    assert s2.updated_files == 0
    assert s2.unchanged_files == 2
    assert s2.embedded_chunks == 0

    # 3. Modify 1 file + delete 1 file
    f1.write_text("# Alpha\n\nAlpha updated content about Dijkstra.\n", encoding="utf-8")
    f2.unlink()
    s3 = store.sync_directory(kb, embedding_provider=prov, embedding_model_id="hash:64")
    assert s3.updated_files == 1
    assert s3.removed_files == 1
    assert s3.total_files == 1
    assert s3.embedded_chunks >= 1

    # 4. Reload persisted index without re-embedding
    loaded = store.load_index(embedding_provider=prov)
    assert len(loaded) == s3.total_chunks
    assert loaded.vectors is not None
    assert loaded.vectors.shape == (len(loaded), 64)
    assert "Dijkstra" in loaded.chunks[0].text
