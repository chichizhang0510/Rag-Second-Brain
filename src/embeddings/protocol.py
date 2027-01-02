"""Embedding provider protocol."""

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
