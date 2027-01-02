"""Paragraph-aware plain-text chunker."""

from __future__ import annotations

import hashlib
from pathlib import Path

from src.chunking.types import Chunk
from src.ingest.pdf_loader import _split_paragraphs_with_overlap


def split_text_file(
    path: Path,
    *,
    max_chunk_chars: int | None = 1800,
    overlap_chars: int = 200,
    tags: tuple[str, ...] = (),
    content_hash: str = "",
) -> list[Chunk]:
    raw = path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return []
    limit = max_chunk_chars if max_chunk_chars and max_chunk_chars > 0 else 1800
    parts = _split_paragraphs_with_overlap(raw, max_chars=limit, overlap_chars=overlap_chars)
    chunks: list[Chunk] = []
    for idx, part in enumerate(parts, start=1):
        chunks.append(
            Chunk(
                chunk_id=f"{path.stem}-txt-{idx}",
                source=path.name,
                heading=path.stem,
                heading_path=f"{path.name} > Part {idx}",
                text=part,
                start_line=1,
                end_line=max(1, part.count("\n") + 1),
                file_type="txt",
                tags=tags,
                page=None,
                content_hash=content_hash or hashlib.sha256(part.encode("utf-8")).hexdigest()[:16],
            )
        )
    return chunks
