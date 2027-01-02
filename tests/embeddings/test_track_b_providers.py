"""Unit tests for Track B embedding providers (Qwen3-Embedding-0.6B & BGE-M3 dense+sparse)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pytest

from src.embeddings.bge_m3_provider import (
    DEFAULT_BGE_M3_REPO,
    BGEM3EmbeddingProvider,
    _extract_sparse_weights,
    sparse_dot_product,
)
from src.embeddings.factory import create_embedding_provider
from src.embeddings.protocol import (
    EmbeddingProvider,
    QueryDocumentEmbeddingProvider,
    SparseEmbeddingProvider,
)
from src.embeddings.qwen3_provider import (
    DEFAULT_QWEN3_MODEL,
    QWEN3_EMBEDDING_FULL_MODEL,
    QWEN3_EMBEDDING_QUANTIZED_MODEL,
    Qwen3EmbeddingProvider,
)


class _FakeFastEmbedModel:
    embedding_size = 1024

    def __init__(self) -> None:
        self.seen_texts: list[str] = []

    def embed(self, texts: list[str], batch_size: int = 16):
        self.seen_texts.extend(texts)
        for idx, _ in enumerate(texts):
            vec = np.zeros(1024, dtype=np.float32)
            vec[idx % 1024] = 3.0
            vec[(idx + 1) % 1024] = 4.0
            yield vec


@dataclass
class _FakeEncoding:
    ids: list[int]
    attention_mask: list[int]


class _FakeTokenizer:
    def encode_batch(self, texts: list[str]) -> list[_FakeEncoding]:
        out: list[_FakeEncoding] = []
        for t in texts:
            toks = [0] + [10 + (ord(ch) % 50) for ch in t[:20]] + [2]
            out.append(_FakeEncoding(ids=toks, attention_mask=[1] * len(toks)))
        return out


class _FakeOutputMeta:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeBGEM3Session:
    def get_outputs(self) -> list[_FakeOutputMeta]:
        return [_FakeOutputMeta("dense_vecs"), _FakeOutputMeta("sparse_vecs")]

    def run(self, output_names: list[str], feeds: dict[str, Any]) -> list[np.ndarray]:
        ids = feeds["input_ids"]
        bsz, seqlen = ids.shape
        dense = np.ones((bsz, 1024), dtype=np.float32)
        for i in range(bsz):
            dense[i, 0] = float(i + 2)
        sparse = np.zeros((bsz, seqlen, 1), dtype=np.float32)
        for i in range(bsz):
            for j in range(seqlen):
                if ids[i, j] not in {0, 1, 2, 3}:
                    sparse[i, j, 0] = float((ids[i, j] % 7) + 0.5)
        outs = []
        for name in output_names:
            if name == "dense_vecs":
                outs.append(dense)
            elif name == "sparse_vecs":
                outs.append(sparse)
        return outs


def test_qwen3_provider_mrl_and_query_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeFastEmbedModel()
    monkeypatch.setattr("src.embeddings.qwen3_provider._load_qwen3_fastembed", lambda m, c: fake)

    prov = Qwen3EmbeddingProvider(model_name="qwen3", output_dim=512)
    assert prov.model_name == QWEN3_EMBEDDING_QUANTIZED_MODEL
    assert prov.dim == 512
    assert isinstance(prov, EmbeddingProvider)
    assert isinstance(prov, QueryDocumentEmbeddingProvider)

    docs = prov.embed_documents(["hello world", "second passage"])
    assert docs.shape == (2, 512)
    norms = np.linalg.norm(docs, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-6)

    q_vecs = prov.embed_queries(["What is epoll?"])
    assert q_vecs.shape == (1, 512)
    assert fake.seen_texts[-1].startswith("Instruct:")
    assert "What is epoll?" in fake.seen_texts[-1]

    # Empty input returns (0, dim)
    empty = prov.embed([])
    assert empty.shape == (0, 512)


def test_qwen3_provider_alias_and_validation() -> None:
    p_full = Qwen3EmbeddingProvider(model_name="qwen3-embedding-0.6b")
    assert p_full.model_name == QWEN3_EMBEDDING_FULL_MODEL
    assert p_full.dim == 1024

    with pytest.raises(ValueError, match="output_dim"):
        Qwen3EmbeddingProvider(output_dim=16)


def test_bge_m3_provider_dense_and_sparse(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_sess = _FakeBGEM3Session()
    fake_tok = _FakeTokenizer()
    monkeypatch.setattr(
        "src.embeddings.bge_m3_provider._load_bge_m3_session",
        lambda repo, mf, cd: (fake_sess, fake_tok, {"dense_vecs", "sparse_vecs"}),
    )

    prov = BGEM3EmbeddingProvider(model_name="bge-m3", batch_size=2, max_length=8192)
    assert prov.model_name == DEFAULT_BGE_M3_REPO
    assert prov.dim == 1024
    assert isinstance(prov, EmbeddingProvider)
    assert isinstance(prov, SparseEmbeddingProvider)

    dense, sparse = prov.embed_dense_and_sparse(["short", "a somewhat longer passage", "mid text"])
    assert dense.shape == (3, 1024)
    assert np.allclose(np.linalg.norm(dense, axis=1), 1.0, atol=1e-6)
    assert len(sparse) == 3
    assert all(len(s) > 0 for s in sparse)
    assert all(0 not in s and 1 not in s and 2 not in s for s in sparse)

    # Sparse dot product symmetry & positivity
    sim = sparse_dot_product(sparse[0], sparse[0])
    assert sim > 0.0
    assert sparse_dot_product({}, sparse[0]) == 0.0

    # Empty input
    d0, s0 = prov.embed_dense_and_sparse([])
    assert d0.shape == (0, 1024)
    assert s0 == []


def test_bge_m3_mrl_and_validation() -> None:
    p = BGEM3EmbeddingProvider(output_dim=512, max_length=8192)
    assert p.dim == 512
    with pytest.raises(ValueError, match="max_length"):
        BGEM3EmbeddingProvider(max_length=16384)
    with pytest.raises(ValueError, match="output_dim"):
        BGEM3EmbeddingProvider(output_dim=2048)


def test_extract_sparse_weights_filters_specials_and_keeps_max() -> None:
    ids = np.array([[0, 42, 42, 2, 1]], dtype=np.int64)
    mask = np.array([[1, 1, 1, 1, 0]], dtype=np.int64)
    weights = np.array([[[5.0], [1.2], [3.4], [9.0], [8.0]]], dtype=np.float32)
    out = _extract_sparse_weights(ids, mask, weights, top_k_tokens=10)
    assert out == [{42: pytest.approx(3.4)}]


def test_factory_routes_bge_m3_and_qwen3() -> None:
    p1 = create_embedding_provider("bge-m3")
    assert isinstance(p1, BGEM3EmbeddingProvider)
    assert p1.model_name == DEFAULT_BGE_M3_REPO

    p2 = create_embedding_provider("qwen3", output_dim=512)
    assert isinstance(p2, Qwen3EmbeddingProvider)
    assert p2.model_name == DEFAULT_QWEN3_MODEL
    assert p2.dim == 512

    # Fastembed provider auto-routes when given BGE-M3 or Qwen3 model names
    p3 = create_embedding_provider("fastembed", model="BAAI/bge-m3")
    assert isinstance(p3, BGEM3EmbeddingProvider)

    p4 = create_embedding_provider("fastembed", model="Qwen/Qwen3-Embedding-0.6B-Q", output_dim=512)
    assert isinstance(p4, Qwen3EmbeddingProvider)
    assert p4.dim == 512
