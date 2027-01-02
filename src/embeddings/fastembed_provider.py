"""Local ONNX neural embeddings via fastembed (no GPU or API key required)."""

from __future__ import annotations

from functools import lru_cache

import numpy as np
from numpy.typing import NDArray

MULTILINGUAL_FASTEMBED_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
ENGLISH_FASTEMBED_MODEL = "BAAI/bge-small-en-v1.5"
DEFAULT_FASTEMBED_MODEL = MULTILINGUAL_FASTEMBED_MODEL


def _l2_normalize(matrix: NDArray[np.float64]) -> NDArray[np.float64]:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms = np.maximum(norms, 1e-12)
    return matrix / norms


@lru_cache(maxsize=4)
def _load_fastembed_model(model_name: str, cache_dir: str | None = None):
    from fastembed import TextEmbedding

    if cache_dir:
        return TextEmbedding(model_name=model_name, cache_dir=cache_dir)
    return TextEmbedding(model_name=model_name)


class FastEmbedProvider:
    """ONNX Runtime neural embedding provider backed by fastembed."""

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
        self._model = _load_fastembed_model(model_name, cache_dir)
        self._dim = int(self._model.embedding_size)

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: list[str]) -> NDArray[np.float64]:
        if not texts:
            return np.zeros((0, self._dim), dtype=np.float64)
        vecs = list(self._model.embed(texts, batch_size=self.batch_size))
        mat = np.asarray(vecs, dtype=np.float64)
        return _l2_normalize(mat)
