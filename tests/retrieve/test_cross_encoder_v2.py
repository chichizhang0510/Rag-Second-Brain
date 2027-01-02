"""Unit tests for configurable CrossEncoderReranker (BGE-v2-m3-int8, Jina-v2, Qwen3-0.6B)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pytest

from src.contracts import ChunkRecord
from src.index.hybrid_store import RetrievedCandidate
from src.retrieve.cross_encoder import (
    BGE_RERANKER_V2_M3_INT8,
    JINA_RERANKER_V2,
    QWEN3_RERANKER_0_6B_REPO,
    CrossEncoderReranker,
    create_reranker,
    is_qwen3_reranker,
    resolve_rerank_model,
    truncate_to_max_tokens,
)
from src.retrieve.types import RetrievalHit


class _FakeTextCrossEncoder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    def rerank(self, query: str, texts: list[str]):
        self.calls.append((query, list(texts)))
        # Score higher if "epoll" appears in text
        return [3.0 if "epoll" in t.lower() else -2.0 for t in texts]


@dataclass
class _FakeEnc:
    ids: list[int]
    attention_mask: list[int]


class _FakeQwenTokenizer:
    def encode_batch(self, prompts: list[str]) -> list[_FakeEnc]:
        return [_FakeEnc(ids=[1, 2, 3, 4], attention_mask=[1, 1, 1, 1]) for _ in prompts]


class _FakeQwenSession:
    def run(self, _out, feeds: dict[str, Any]):
        bsz = feeds["input_ids"].shape[0]
        # [no_logit, yes_logit]: alternating relevant / irrelevant
        logits = np.array([[-2.0, 2.5] if i % 2 == 0 else [2.5, -2.0] for i in range(bsz)], dtype=np.float32)
        return [logits]


def test_model_alias_resolution() -> None:
    assert resolve_rerank_model("bge-reranker-v2-m3-int8") == BGE_RERANKER_V2_M3_INT8
    assert resolve_rerank_model("jina-reranker-v2") == JINA_RERANKER_V2
    assert resolve_rerank_model("qwen3-reranker-0.6b") == QWEN3_RERANKER_0_6B_REPO
    assert is_qwen3_reranker("qwen3-reranker-0.6b")
    assert not is_qwen3_reranker("bge-reranker-v2-m3-int8")


def test_truncate_to_max_tokens_en_and_cjk() -> None:
    long_en = " ".join(f"word{i}" for i in range(700))
    trimmed_en = truncate_to_max_tokens(long_en, max_tokens=512)
    assert len(trimmed_en.split()) <= 512

    long_zh = "动态规划最优子结构" * 100
    trimmed_zh = truncate_to_max_tokens(long_zh, max_tokens=50)
    assert len(trimmed_zh) <= 50


def test_score_and_top16_window_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeTextCrossEncoder()
    monkeypatch.setattr("src.retrieve.cross_encoder._load_cross_encoder", lambda m, c: fake)

    rr = create_reranker("jina-reranker-v2", max_candidates=16, max_tokens=512)
    assert rr.model_name == JINA_RERANKER_V2

    # Direct score(query, passages) reusable by Track E for sentence attribution
    probs = rr.score("What is epoll?", ["epoll uses red-black tree", "TCP handshake"])
    assert len(probs) == 2
    assert probs[0] > 0.9
    assert probs[1] < 0.2
    assert rr.score("q", []) == []

    # Create 25 hits -> rerank must only score top-16 window!
    hits = [
        RetrievalHit(
            chunk_id=f"c{i}",
            source="os.md",
            heading=f"H{i}",
            heading_path=f"H{i}",
            text=("epoll " if i == 10 else "other ") + ("token " * 600),
            score=float(25 - i),
        )
        for i in range(25)
    ]
    out = rr.rerank("epoll", hits, top_k=5)
    assert len(out) == 5
    assert out[0].chunk_id == "c10"
    assert "rerank" in out[0].channels
    # Verify only 16 passages were passed to the cross-encoder and each was truncated <= 512 tokens
    _, scored_passages = fake.calls[-1]
    assert len(scored_passages) == 16
    assert all(len(p.split()) <= 512 for p in scored_passages)


def test_rerank_candidates_with_qwen3_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "src.retrieve.cross_encoder._load_qwen3_reranker",
        lambda repo, mf, cd: (_FakeQwenSession(), _FakeQwenTokenizer(), ["input_ids", "attention_mask"]),
    )
    rr = CrossEncoderReranker(model_name="qwen3-reranker-0.6b", max_candidates=16, max_tokens=512)
    cands = [
        RetrievedCandidate(
            chunk=ChunkRecord(
                chunk_id=f"doc:0:{i}",
                parent_id="doc:0",
                rel_path="a.md",
                file_type="md",
                heading_path=f"H{i}",
                contextual_header=f"a.md > H{i}",
                text=f"passage {i}",
                parent_text=f"parent {i}",
                sibling_headings=(),
                content_kind="prose",
                page_number=None,
                start_line=1,
                end_line=5,
                tags=(),
            ),
            score=0.5,
            channels=("dense", "bm25"),
            rank=i + 1,
        )
        for i in range(4)
    ]
    rescored = rr.rerank_candidates("test query", cands, top_k=2)
    assert len(rescored) == 2
    assert rescored[0].score > 0.9
    assert rescored[0].rank == 1
    assert "rerank" in rescored[0].channels
