"""Deterministic offline embeddings via feature hashing (no API keys)."""

from __future__ import annotations

import hashlib

import numpy as np
from numpy.typing import NDArray

from src.retrieve.tokenize import tokenize


def _l2_normalize(matrix: NDArray[np.float64]) -> NDArray[np.float64]:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms = np.maximum(norms, 1e-12)
    return matrix / norms


class HashEmbeddingProvider:
    """Bag-of-tokens hashed into a fixed-dim dense space.

    Not a substitute for production embedding models; intended for
    offline tests and local demos without network access.
    """

    def __init__(self, dim: int = 256, *, seed: str = "rag-second-brain") -> None:
        if dim <= 0:
            raise ValueError("dim must be positive")
        self._dim = dim
        self._seed = seed

    @property
    def dim(self) -> int:
        return self._dim

    def _token_index(self, token: str) -> tuple[int, float]:
        digest = hashlib.sha256(f"{self._seed}:{token}".encode("utf-8")).digest()
        idx = int.from_bytes(digest[:8], "big") % self._dim
        sign = 1.0 if digest[8] % 2 == 0 else -1.0
        return idx, sign

    def embed(self, texts: list[str]) -> NDArray[np.float64]:
        out = np.zeros((len(texts), self._dim), dtype=np.float64)
        for row, text in enumerate(texts):
            for tok in tokenize(text):
                idx, sign = self._token_index(tok)
                out[row, idx] += sign
        return _l2_normalize(out)
