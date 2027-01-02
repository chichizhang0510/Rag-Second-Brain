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
