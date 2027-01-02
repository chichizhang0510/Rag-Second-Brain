"""Regression tests for sanitization, anti-mixing, deduplication, and cross-lingual grounding."""

from __future__ import annotations

from src.augment.builder import build_augmented
from src.augment.citations import verify_citations
from src.augment.sanitize import clean_text_for_display
from src.augment.types import AugmentOptions
from src.chunking.types import Chunk
from src.index.corpus import ChunkIndex
from src.llm_client.local_extractive import LocalExtractiveLLM
from src.retrieve.pipeline import retrieve_from_index
from src.retrieve.types import RetrievalConfig, RetrievalHit


def test_clean_text_strips_markdown_and_html() -> None:
    raw = '> [algorithm - Big-O](https://example.com) **important** <img src="x.png"> `O(n log n)`'
    cleaned = clean_text_for_display(raw)
    assert "https://" not in cleaned
    assert "<img" not in cleaned
    assert "**" not in cleaned
    assert "algorithm - Big-O" in cleaned
    assert "O(n log n)" in cleaned


def test_extractive_does_not_mix_unrelated_chinese_passages() -> None:
    hits = [
        RetrievalHit(
            chunk_id="dl-1",
            source="deadlock.md",
            heading="死锁",
            heading_path="deadlock.md > 死锁",
            text="死锁的四个必要条件：互斥、持有并等待、不可抢占、循环等待。",
            score=0.9,
        ),
        RetrievalHit(
            chunk_id="dp-1",
            source="dp.md",
            heading="动态规划",
            heading_path="dp.md > 动态规划",
            text="动态规划是一个通过记忆化避免重复计算子问题的算法设计方法。",
            score=0.4,
        ),
        RetrievalHit(
            chunk_id="lru-1",
            source="os.md",
            heading="页面置换",
            heading_path="os.md > 页面置换",
            text="LRU 是最常用的页面置换算法，淘汰最近最少使用的页面。",
            score=0.3,
        ),
    ]
    llm = LocalExtractiveLLM()
    msgs, cits = build_augmented(hits, "死锁的四个必要条件是什么？", AugmentOptions(language="zh"))
    ans = llm.generate(msgs)
    ver = verify_citations(ans, num_sources=len(cits))
    assert not ver.is_abstention
    assert "[1]" in ans
    assert "[2]" not in ans
    assert "[3]" not in ans
    assert "动态规划" not in ans
    assert "页面置换" not in ans


def test_retrieval_deduplicates_near_identical_and_heading_only_chunks() -> None:
    chunks = [
        Chunk("h-only", "raft-review.md", "Raft review", "raft-review.md > Raft review", "# Raft review", 1, 1),
        Chunk(
            "att-1",
            "attention.md",
            "Attention",
            "attention.md > Attention",
            "Scaled dot-product attention computes softmax of QK^T divided by sqrt(d_k) multiplied by V.",
            1,
            5,
        ),
        Chunk(
            "att-copy",
            "attention-copy.md",
            "Attention",
            "attention-copy.md > Attention",
            "Scaled dot-product attention computes softmax of QK^T divided by sqrt(d_k) multiplied by V.",
            1,
            5,
        ),
        Chunk(
            "raft-1",
            "raft.md",
            "Election",
            "raft.md > Election",
            "Raft leader election uses randomized timeouts and majority quorum votes.",
            1,
            5,
        ),
    ]
    idx = ChunkIndex(chunks=chunks)
    hits = retrieve_from_index("scaled dot-product attention", idx, RetrievalConfig(top_k=5, mode="bm25"))
    sources = [h.source for h in hits]
    assert "raft-review.md" not in sources
    assert len([s for s in sources if "attention" in s]) == 1


def test_headings_and_fragments_excluded_from_answers() -> None:
    hits = [
        RetrievalHit(
            chunk_id="raft-1",
            source="raft.md",
            heading="Raft summary (copied from lecture)",
            heading_path="raft.md > Raft summary (copied from lecture)",
            text=(
                "# Raft summary (copied from lecture)\n\n"
                "tags: distributed, consensus\n\n"
                "A Raft follower becomes a candidate when its randomized election timeout expires "
                "without receiving a heartbeat from the current leader.\n\n"
                "interception attacks by."
            ),
            score=0.95,
        ),
    ]
    llm = LocalExtractiveLLM()
    msgs, cits = build_augmented(hits, "How does Raft elect a leader?", AugmentOptions(language="en"))
    ans = llm.generate(msgs)
    assert "copied from lecture" not in ans.lower()
    assert "tags:" not in ans.lower()
    assert "attacks by." not in ans.lower()
    assert "candidate" in ans.lower()
    assert "[1]" in ans


def test_near_duplicate_sentences_are_deduplicated() -> None:
    hits = [
        RetrievalHit(
            chunk_id="cap-1",
            source="cap.md",
            heading="CAP",
            heading_path="cap.md > CAP",
            text=(
                "During a network partition, the CAP theorem requires choosing between consistency and availability. "
                "During a network partition, the CAP theorem requires choosing between strong consistency and availability."
            ),
            score=0.9,
        ),
    ]
    llm = LocalExtractiveLLM()
    msgs, _ = build_augmented(hits, "What is the CAP theorem?", AugmentOptions(language="en"))
    ans = llm.generate(msgs)
    assert ans.count("[1]") == 1


def test_same_language_preferred_when_evidence_exists() -> None:
    hits = [
        RetrievalHit(
            chunk_id="cap-zh",
            source="cap_zh.md",
            heading="CAP 定理",
            heading_path="cap_zh.md > CAP 定理",
            text="在分布式系统中，CAP 定理指出网络分区发生时必须在一致性和可用性之间权衡。",
            score=0.9,
        ),
        RetrievalHit(
            chunk_id="cap-en",
            source="cap_en.md",
            heading="CAP Theorem",
            heading_path="cap_en.md > CAP Theorem",
            text="The CAP theorem states that during a network partition a distributed store must choose between consistency and availability.",
            score=0.88,
        ),
    ]
    llm = LocalExtractiveLLM()
    msgs, _ = build_augmented(hits, "What is the CAP theorem?", AugmentOptions(language="en"))
    ans = llm.generate(msgs)
    assert "CAP theorem" in ans
    assert "分布式" not in ans


def test_true_relevance_labels_do_not_mark_unrelated_uncited_high() -> None:
    from src.api.app import _compute_true_relevance_labels
    from src.embeddings.hash_provider import HashEmbeddingProvider

    hits = [
        RetrievalHit("c1", "cap.md", "CAP", "cap.md > CAP", "CAP theorem consistency availability partition.", 0.016),
        RetrievalHit("c2", "cooking.md", "Pasta", "cooking.md > Pasta", "Boil salted water for ten minutes.", 0.015),
    ]
    labels = _compute_true_relevance_labels(
        "What is the CAP theorem?",
        hits,
        cited_set={1},
        abstained=False,
        embedding_provider=HashEmbeddingProvider(dim=32),
    )
    assert labels[1] != "High"


def test_renumber_citations_orders_by_appearance() -> None:
    from src.augment.citations import renumber_citations

    ans, order = renumber_citations("First point [4]. Second point [2]. Repeat [4].", num_sources=5)
    assert ans == "First point [1]. Second point [2]. Repeat [1]."
    assert order[:2] == [4, 2]
    assert sorted(order) == [1, 2, 3, 4, 5]


def test_leading_connector_stripped_and_colon_stub_rejected() -> None:
    from src.llm_client.local_extractive import _build_contiguous_windows, _strip_leading_connector

    assert _strip_leading_connector("However, revoking a JWT requires a denylist.") == "Revoking a JWT requires a denylist."
    assert _strip_leading_connector("此外，系统还会缓存结果。") == "系统还会缓存结果。"

    wins = _build_contiguous_windows(["RSA 的关键点在于加密和解密用的是不同的密钥：", "公钥对外公开，用来加密。"])
    assert all(not w.rstrip().endswith(("：", ":")) for w, _ in wins)
    assert any("公钥对外公开" in w for w, _ in wins)


def test_calibrated_source_labels_match_evidence_level() -> None:
    from src.api.app import _compute_true_relevance_labels
    from src.embeddings.hash_provider import HashEmbeddingProvider

    hits = [
        RetrievalHit("c1", "a.md", "A", "a.md > A", "Text A", 0.9),
        RetrievalHit("c2", "b.md", "B", "b.md > B", "Text B", 0.1),
    ]
    labels = _compute_true_relevance_labels(
        "Question",
        hits,
        cited_set={1},
        abstained=False,
        embedding_provider=HashEmbeddingProvider(dim=32),
        calibrated_scores=[0.91, 0.04],
    )
    assert labels == ["High", "Low"]
