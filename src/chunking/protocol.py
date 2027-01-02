"""Chunker protocol for pluggable ingestion backends."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from src.chunking.types import Chunk


@runtime_checkable
class Chunker(Protocol):
    """Split one source file into retrieval chunks."""

    def split(self, path: Path, *, max_chunk_chars: int | None = None) -> list[Chunk]:
        """Return chunks for ``path``."""
