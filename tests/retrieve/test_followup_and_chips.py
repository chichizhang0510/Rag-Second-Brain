"""Tests for multi-turn follow-up resolution and verified suggestion chips."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from src.api.app import _is_good_chip_heading, create_app
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.retrieve.followup import is_followup_question, resolve_followup_query


def test_followup_detection_and_resolution_en_and_zh() -> None:
    history = [
        (
            "What is the difference between a mutex and a spinlock?",
            "A mutex puts a waiting thread to sleep, whereas a spinlock busy-waits. [1]",
        )
    ]
    assert is_followup_question("Why?")
    assert is_followup_question("Tell me more")
    assert is_followup_question("What about the other one?")
    assert not is_followup_question("How does Raft elect a leader in a distributed cluster?")

    resolved = resolve_followup_query("What about the other one?", history)
    assert "mutex" in resolved and "spinlock" in resolved

    zh_hist = [("MVCC 是什么？", "MVCC 保留多版本数据以实现读写不阻塞。[1]")]
    assert is_followup_question("它和快照隔离有什么关系？")
    zh_res = resolve_followup_query("它和快照隔离有什么关系？", zh_hist)
    assert "MVCC" in zh_res and "快照隔离" in zh_res


def test_chip_heading_filter_rejects_junk_and_dates() -> None:
    assert not _is_good_chip_heading("<preamble>")
    assert not _is_good_chip_heading("<no heading>")
    assert not _is_good_chip_heading("2025.9.5")
    assert not _is_good_chip_heading("budget")
    assert not _is_good_chip_heading("Overview")
    assert _is_good_chip_heading("Raft Leader Election")
    assert _is_good_chip_heading("死锁的四个必要条件")


def test_custom_corpus_suggestions_are_verified_against_pipeline(tmp_path: Path) -> None:
    kb = tmp_path / "custom_kb"
    kb.mkdir()
    (kb / "notes.md").write_text(
        "# 2025.9.5\n\nShort.\n\n"
        "# Raft Leader Election\n\n"
        "Raft Leader Election uses randomized election timeouts and majority quorum votes to choose a single leader safely.\n",
        encoding="utf-8",
    )
    app = create_app(kb_dir=kb, index_dir=tmp_path / ".idx", embedding_provider=HashEmbeddingProvider(dim=64))
    client = TestClient(app)
    stats = client.get("/api/stats").json()
    assert stats["is_sample_corpus"] is False
    labels = [s["label"] for s in stats["sample_questions"]]
    assert "2025.9.5" not in labels
    for s in stats["sample_questions"]:
        resp = client.post("/api/query", json={"question": s["query"]}).json()
        assert resp["abstained"] is False
