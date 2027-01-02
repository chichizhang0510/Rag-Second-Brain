"""Regression tests for corrupt PDF resilience, empty files, rel_path, and staleness."""

from __future__ import annotations

import os
from pathlib import Path

from src.embeddings.hash_provider import HashEmbeddingProvider
from src.index.store import PersistentIndexStore
from src.ingest.pipeline import ingest_directory_with_errors


def test_corrupt_pdf_is_skipped_without_crashing_sync(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "good.md").write_text("# Good\n\nRaft consensus elects a leader.\n", encoding="utf-8")
    (kb / "bad.pdf").write_bytes(b"not a real pdf junk content")

    docs, skipped = ingest_directory_with_errors(kb)
    assert len(docs) == 1
    assert len(skipped) == 1
    assert skipped[0].rel_path == "bad.pdf"

    store = PersistentIndexStore(tmp_path / ".idx")
    provider = HashEmbeddingProvider(dim=32)
    stats = store.sync_directory(kb, embedding_provider=provider, embedding_model_id="hash:32")
    assert stats.total_files == 1
    assert stats.total_chunks >= 1
    assert len(stats.skipped_files) == 1
    assert stats.skipped_files[0].rel_path == "bad.pdf"

    # Second sync should not report stale because bad.pdf is tracked as skipped
    stale = store.check_staleness(kb)
    assert stale.is_stale is False


def test_empty_file_not_recounted_as_updated_on_resync(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "empty-note.md").write_text("", encoding="utf-8")
    (kb / "real.md").write_text("# Title\n\nSome content here.\n", encoding="utf-8")

    store = PersistentIndexStore(tmp_path / ".idx")
    provider = HashEmbeddingProvider(dim=32)
    s1 = store.sync_directory(kb, embedding_provider=provider, embedding_model_id="hash:32")
    assert s1.added_files == 2

    s2 = store.sync_directory(kb, embedding_provider=provider, embedding_model_id="hash:32")
    assert s2.updated_files == 0
    assert s2.added_files == 0
    assert s2.unchanged_files == 2


def test_rel_path_preserved_and_staleness_detected(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    sub = kb / "systems" / "consensus"
    sub.mkdir(parents=True)
    note = sub / "raft.md"
    note.write_text("# Raft\n\nLeader election uses majority votes.\n", encoding="utf-8")

    store = PersistentIndexStore(tmp_path / ".idx")
    provider = HashEmbeddingProvider(dim=32)
    store.sync_directory(kb, embedding_provider=provider, embedding_model_id="hash:32")
    idx = store.load_index(embedding_provider=provider)
    assert len(idx.chunks) == 1
    assert idx.chunks[0].rel_path == "systems/consensus/raft.md"

    assert store.check_staleness(kb).is_stale is False

    # Modify file with a newer mtime
    note.write_text("# Raft\n\nQuorum requires (N/2)+1 votes.\n", encoding="utf-8")
    os.utime(note, (note.stat().st_atime + 2, note.stat().st_mtime + 2))
    stale = store.check_staleness(kb)
    assert stale.is_stale is True
    assert stale.modified_count == 1
