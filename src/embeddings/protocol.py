"""Embedding provider protocols (dense, sparse, and query/document aware)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

import numpy as np
from numpy.typing import NDArray


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Maps texts to L2-normalized dense vectors."""

    @property
    def dim(self) -> int:
        """Vector dimensionality."""

    def embed(self, texts: list[str]) -> NDArray[np.float64]:
        """Return shape (len(texts), dim), each row L2-normalized."""


@runtime_checkable
class SparseEmbeddingProvider(Protocol):
    """Optional capability for models that emit lexical sparse weights (e.g. BGE-M3)."""

    def embed_sparse(self, texts: list[str]) -> list[dict[int, float]]:
        """Return one sparse {token_id: weight} map per input text."""

    def embed_dense_and_sparse(
        self, texts: list[str]
    ) -> tuple[NDArray[np.float64], list[dict[int, float]]]:
        """Compute L2-normalized dense vectors and sparse lexical weights in one pass."""


@runtime_checkable
class QueryDocumentEmbeddingProvider(Protocol):
    """Optional capability for asymmetric models that format queries differently from documents."""

    def embed_queries(self, queries: list[str]) -> NDArray[np.float64]:
        """Embed search queries (applying model-specific instruction prefixes if any)."""

    def embed_documents(self, documents: list[str]) -> NDArray[np.float64]:
        """Embed corpus documents/passages without query instruction prefixes."""
