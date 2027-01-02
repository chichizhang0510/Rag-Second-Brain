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


def test_suggestions_are_natural_questions_not_bare_headings_and_cached(tmp_path: Path) -> None:
    kb = tmp_path / "team_kb"
    kb.mkdir()
    (kb / "workflow.md").write_text(
        "# Branch naming\n\n"
        "Branch naming uses feature/<ticket>-<slug> for features and fix/<ticket>-<slug> for bug fixes.\n\n"
        "# Code review rules\n\n"
        "Code review rules require at least one approving peer review and passing CI checks before merging.\n\n"
        "# Hotfix process\n\n"
        "The hotfix process branches from the production release tag, applies a minimal patch, and merges back to main.\n\n"
        "# Running Time Analysis\n\n"
        "Running time analysis inspects asymptotic upper bounds for loops and recursive calls.\n",
        encoding="utf-8",
    )
    idx_dir = tmp_path / ".idx"
    app = create_app(kb_dir=kb, index_dir=idx_dir, embedding_provider=HashEmbeddingProvider(dim=64))
    client = TestClient(app)
    stats = client.get("/api/stats").json()
    chips = stats["sample_questions"]
    assert len(chips) >= 1
    for chip in chips:
        # Must be a natural question ending with ? or ？, not a bare heading
        assert chip["label"].endswith(("?", "？")), f"Chip label is not a question: {chip!r}"
        assert chip["query"].endswith(("?", "？")), f"Chip query is not a question: {chip!r}"
        assert chip["label"] not in {"Branch naming", "Code review rules", "Hotfix process", "Running Time Analysis"}

    # Verify persistent cache file was written and reused on restart
    cache_path = idx_dir / "suggestions_cache.json"
    assert cache_path.is_file()
    app2 = create_app(kb_dir=kb, index_dir=idx_dir, embedding_provider=HashEmbeddingProvider(dim=64))
    client2 = TestClient(app2)
    stats2 = client2.get("/api/stats").json()
    assert stats2["sample_questions"] == chips


def test_chinese_corpus_suggestions_are_chinese_questions(tmp_path: Path) -> None:
    kb = tmp_path / "zh_kb"
    kb.mkdir()
    (kb / "os.md").write_text(
        "# 死锁的四个必要条件\n\n"
        "死锁的四个必要条件是互斥、占有并等待、不可剥夺和循环等待，破坏其中任意一个条件即可预防死锁。\n",
        encoding="utf-8",
    )
    app = create_app(kb_dir=kb, index_dir=tmp_path / ".idx", embedding_provider=HashEmbeddingProvider(dim=64))
    client = TestClient(app)
    chips = client.get("/api/stats").json()["sample_questions"]
    assert len(chips) >= 1
    for chip in chips:
        assert chip["label"].endswith("？")
        assert chip["query"].endswith("？")
