"""OpenAI-compatible embedding provider (optional; requires API key)."""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray
from openai import OpenAI

from src.config.settings import RagSettings


def _l2_normalize(matrix: NDArray[np.float64]) -> NDArray[np.float64]:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms = np.maximum(norms, 1e-12)
    return matrix / norms


class OpenAIEmbeddingProvider:
    """Dense embeddings via an OpenAI-compatible embeddings endpoint."""

    def __init__(
        self,
        settings: RagSettings,
        *,
        client: OpenAI | None = None,
        dim: int | None = None,
    ) -> None:
        api_key = settings.require_api_key()
        self._client = client or OpenAI(
            api_key=api_key,
            base_url=settings.openai_base_url,
        )
        self._model = settings.embedding_model
        self._dim = dim or settings.embedding_dim

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: list[str]) -> NDArray[np.float64]:
        if not texts:
            return np.zeros((0, self._dim), dtype=np.float64)
        response = self._client.embeddings.create(model=self._model, input=texts)
        ordered = sorted(response.data, key=lambda row: row.index)
        matrix = np.array([row.embedding for row in ordered], dtype=np.float64)
        if matrix.shape[1] != self._dim:
            # Allow provider-native dims; update reported dim to match.
            self._dim = int(matrix.shape[1])
        return _l2_normalize(matrix)
