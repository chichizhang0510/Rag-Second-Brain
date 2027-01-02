"""Page- and paragraph-aware PDF chunker using pypdf."""

from __future__ import annotations

import hashlib
from pathlib import Path

from pypdf import PdfReader

from src.chunking.types import Chunk


def _split_paragraphs_with_overlap(
    text: str,
    *,
    max_chars: int,
    overlap_chars: int,
) -> list[str]:
    cleaned = text.strip()
    if not cleaned:
        return []
    if max_chars <= 0 or len(cleaned) <= max_chars:
        return [cleaned]

    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
    parts: list[str] = []
    buf = ""
    for para in paragraphs:
        candidate = f"{buf}\n\n{para}".strip() if buf else para
        if len(candidate) <= max_chars:
            buf = candidate
            continue
        if buf:
            parts.append(buf)
            tail = buf[-overlap_chars:].strip() if overlap_chars > 0 else ""
            buf = f"{tail}\n\n{para}".strip() if tail and len(tail) + len(para) + 2 <= max_chars else para
        else:
            step = max(1, max_chars - max(0, overlap_chars))
            for i in range(0, len(para), step):
                piece = para[i : i + max_chars].strip()
                if piece:
                    parts.append(piece)
                if i + max_chars >= len(para):
                    break
            buf = ""
    if buf:
        parts.append(buf)
    return parts


def split_pdf_file(
    path: Path,
    *,
    max_chunk_chars: int | None = 1800,
    overlap_chars: int = 200,
    tags: tuple[str, ...] = (),
    content_hash: str = "",
) -> list[Chunk]:
    """Extract text from each page of a PDF and produce page-attributed chunks."""
    try:
        reader = PdfReader(str(path))
        pages = list(reader.pages)
    except Exception as exc:
        raise ValueError(f"Unreadable or corrupt PDF ({path.name}): {exc}") from exc

    source = path.name
    stem = path.stem
    limit = max_chunk_chars if max_chunk_chars and max_chunk_chars > 0 else 1800
    chunks: list[Chunk] = []

    for page_num, page in enumerate(pages, start=1):
        try:
            raw = (page.extract_text() or "").strip()
        except Exception:
            continue
        if not raw:
            continue
        parts = _split_paragraphs_with_overlap(raw, max_chars=limit, overlap_chars=overlap_chars)
        for part_idx, part in enumerate(parts, start=1):
            suffix = f"-p{part_idx}" if len(parts) > 1 else ""
            chunk_id = f"{stem}-page-{page_num}{suffix}"
            chunks.append(
                Chunk(
                    chunk_id=chunk_id,
                    source=source,
                    heading=f"Page {page_num}",
                    heading_path=f"{source} > Page {page_num}",
                    text=part,
                    start_line=page_num,
                    end_line=page_num,
                    file_type="pdf",
                    tags=tags,
                    page=page_num,
                    content_hash=content_hash or hashlib.sha256(part.encode("utf-8")).hexdigest()[:16],
                )
            )
    return chunks
