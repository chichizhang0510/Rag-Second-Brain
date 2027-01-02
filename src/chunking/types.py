"""Core Chunk data structure for multi-format knowledge ingestion."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Chunk:
    """One logical section of an ingested knowledge document."""

    chunk_id: str
    source: str
    heading: str
    heading_path: str
    text: str
    start_line: int
    end_line: int
    file_type: str = "md"
    tags: tuple[str, ...] = ()
    page: int | None = None
    content_hash: str = ""
    rel_path: str = ""
