"""Qwen3-Embedding-0.6B ONNX provider (quantized INT8/Q via fastembed, 32K context, MRL)."""

from __future__ import annotations

import os
from functools import lru_cache

import numpy as np
from numpy.typing import NDArray

QWEN3_EMBEDDING_QUANTIZED_MODEL = "Qwen/Qwen3-Embedding-0.6B-Q"
QWEN3_EMBEDDING_FULL_MODEL = "Qwen/Qwen3-Embedding-0.6B"
DEFAULT_QWEN3_MODEL = QWEN3_EMBEDDING_QUANTIZED_MODEL
DEFAULT_QWEN3_QUERY_INSTRUCTION = (
    "Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery: "
)
_QWEN3_NATIVE_DIM = 1024


def _l2_normalize(matrix: NDArray[np.float64]) -> NDArray[np.float64]:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms = np.maximum(norms, 1e-12)
    return matrix / norms


def _resolve_qwen3_model_name(model_name: str) -> str:
    lowered = model_name.strip().lower()
    if lowered in {"qwen3", "qwen3-embedding-0.6b-q", "qwen3-embedding-0.6b-int8", "qwen/qwen3-embedding-0.6b-q"}:
        return QWEN3_EMBEDDING_QUANTIZED_MODEL
    if lowered in {"qwen3-embedding-0.6b", "qwen/qwen3-embedding-0.6b"}:
        return QWEN3_EMBEDDING_FULL_MODEL
    return model_name


@lru_cache(maxsize=2)
def _load_qwen3_fastembed(model_name: str, cache_dir: str | None = None):
    from fastembed import TextEmbedding

    threads = min(4, max(1, os.cpu_count() or 2))
    kwargs: dict[str, object] = {"model_name": model_name, "threads": threads}
    if cache_dir:
        kwargs["cache_dir"] = cache_dir
    return TextEmbedding(**kwargs)  # type: ignore[arg-type]


class Qwen3EmbeddingProvider:
    """Lazy-loaded Qwen3-Embedding-0.6B ONNX provider with Matryoshka dimension support.

    Supports 32K-token context (no 128-token truncation), works on CPU Linux and
    Apple Silicon via ONNX Runtime, and applies the recommended retrieval instruction
    prefix on queries when called via embed_queries.
    """

    def __init__(
        self,
        model_name: str = DEFAULT_QWEN3_MODEL,
        *,
        output_dim: int | None = None,
        cache_dir: str | None = None,
        batch_size: int = 8,
        query_instruction: str = DEFAULT_QWEN3_QUERY_INSTRUCTION,
    ) -> None:
        resolved = _resolve_qwen3_model_name(model_name)
        if output_dim is not None and (output_dim < 32 or output_dim > _QWEN3_NATIVE_DIM):
            raise ValueError(f"output_dim must be between 32 and {_QWEN3_NATIVE_DIM}, got {output_dim}")
        self.model_name = resolved
        self.output_dim = output_dim
        self.cache_dir = cache_dir
        self.batch_size = max(1, batch_size)
        self.query_instruction = query_instruction
        self._model = None
        self._native_dim: int = _QWEN3_NATIVE_DIM

    def _ensure_model(self):
        if self._model is None:
            model = _load_qwen3_fastembed(self.model_name, self.cache_dir)
            self._model = model
            self._native_dim = int(model.embedding_size)
        return self._model

    @property
    def dim(self) -> int:
        if self.output_dim is not None:
            return min(self.output_dim, self._native_dim)
        return self._native_dim

    def _postprocess(self, vecs: list[NDArray[np.float32]]) -> NDArray[np.float64]:
        mat = np.asarray(vecs, dtype=np.float64)
        if self.output_dim is not None and mat.shape[1] > self.output_dim:
            mat = mat[:, : self.output_dim]
        return _l2_normalize(mat)

    def embed(self, texts: list[str]) -> NDArray[np.float64]:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float64)
        model = self._ensure_model()
        vecs = list(model.embed(texts, batch_size=self.batch_size))
        return self._postprocess(vecs)

    def embed_documents(self, documents: list[str]) -> NDArray[np.float64]:
        return self.embed(documents)

    def embed_queries(self, queries: list[str]) -> NDArray[np.float64]:
        if not queries:
            return np.zeros((0, self.dim), dtype=np.float64)
        prefixed = [
            q if q.startswith("Instruct:") else f"{self.query_instruction}{q}"
            for q in queries
        ]
        return self.embed(prefixed)
