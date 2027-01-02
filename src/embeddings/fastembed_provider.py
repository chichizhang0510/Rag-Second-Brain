"""Local ONNX neural embeddings via fastembed (no GPU or API key required)."""

from __future__ import annotations

import os
from functools import lru_cache

import numpy as np
from numpy.typing import NDArray

MULTILINGUAL_FASTEMBED_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
ENGLISH_FASTEMBED_MODEL = "BAAI/bge-small-en-v1.5"
DEFAULT_FASTEMBED_MODEL = MULTILINGUAL_FASTEMBED_MODEL

_KNOWN_DIMS: dict[str, int] = {
    MULTILINGUAL_FASTEMBED_MODEL: 384,
    ENGLISH_FASTEMBED_MODEL: 384,
}


def _l2_normalize(matrix: NDArray[np.float64]) -> NDArray[np.float64]:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms = np.maximum(norms, 1e-12)
    return matrix / norms


@lru_cache(maxsize=2)
def _load_fastembed_model(model_name: str, cache_dir: str | None = None):
    from fastembed import TextEmbedding

    threads = min(4, max(1, os.cpu_count() or 2))
    if cache_dir:
        return TextEmbedding(model_name=model_name, cache_dir=cache_dir, threads=threads)
    return TextEmbedding(model_name=model_name, threads=threads)


class FastEmbedProvider:
    """Lazy-loaded ONNX Runtime neural embedding provider backed by fastembed."""

    def __init__(
        self,
        model_name: str = DEFAULT_FASTEMBED_MODEL,
        *,
        cache_dir: str | None = None,
        batch_size: int = 64,
    ) -> None:
        self.model_name = model_name
        self.cache_dir = cache_dir
        self.batch_size = batch_size
        self._model = None
        self._dim: int | None = _KNOWN_DIMS.get(model_name)

    def _ensure_model(self):
        if self._model is None:
            model = _load_fastembed_model(self.model_name, self.cache_dir)
            self._model = model
            self._dim = int(model.embedding_size)
        return self._model

    @property
    def dim(self) -> int:
        if self._dim is None:
            self._ensure_model()
        assert self._dim is not None
        return self._dim

    def embed(self, texts: list[str]) -> NDArray[np.float64]:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float64)
        model = self._ensure_model()
        vecs = list(model.embed(texts, batch_size=self.batch_size))
        mat = np.asarray(vecs, dtype=np.float64)
        return _l2_normalize(mat)
