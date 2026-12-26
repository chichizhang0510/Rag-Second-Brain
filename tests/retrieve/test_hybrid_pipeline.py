from pathlib import Path

from src.embeddings.hash_provider import HashEmbeddingProvider
from src.index.corpus import ChunkIndex
from src.retrieve.pipeline import retrieve_from_directory, retrieve_from_index
from src.retrieve.types import RetrievalConfig


def test_hybrid_retrieve_from_tmp_kb(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "note.md").write_text(
        "# Fibonacci\n\nThe fibonacci sequence is recursive memoization.\n\n"
        "# Hashing\n\nHash tables use buckets and collision resolution.\n",
        encoding="utf-8",
    )
    provider = HashEmbeddingProvider(dim=64)
    hits = retrieve_from_directory(
        "fibonacci memoization",
        kb,
        RetrievalConfig(top_k=2, mode="hybrid", fusion_k=4),
        embedding_provider=provider,
    )
    assert isinstance(hits, list)
    assert hits
    assert all(h.score >= 0 for h in hits)


def test_bm25_mode_skips_dense(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "a.md").write_text("# Topic\n\nfibonacci numbers\n", encoding="utf-8")
    (kb / "b.md").write_text("# Other\n\nhash table buckets\n", encoding="utf-8")
    hits = retrieve_from_directory(
        "fibonacci",
        kb,
        RetrievalConfig(top_k=1, mode="bm25"),
    )
    assert hits
    assert hits[0].channels == ("bm25",)
    assert "fibonacci" in hits[0].text.lower()


def test_retrieve_from_index_with_rerank(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "note.md").write_text(
        "# A\n\nalpha beta gamma\n\n# B\n\ndelta epsilon\n",
        encoding="utf-8",
    )
    provider = HashEmbeddingProvider(dim=32)
    index = ChunkIndex.from_directory(kb, embedding_provider=provider)
    hits = retrieve_from_index(
        "alpha beta",
        index,
        RetrievalConfig(top_k=2, mode="hybrid", enable_rerank=True),
        embedding_provider=provider,
    )
    assert hits
    assert "rerank" in hits[0].channels
