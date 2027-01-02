"""Paragraph-aware plain-text chunker and encoding-aware text reader."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from src.chunking.types import Chunk
from src.ingest.pdf_loader import _split_paragraphs_with_overlap

logger = logging.getLogger(__name__)


def read_text_with_encoding(path: Path) -> tuple[str, str | None]:
    """Read a text/Markdown file, detecting non-UTF-8 encodings instead of inserting replacement chars.

    Returns (decoded_text, warning_or_none).
    """
    raw_bytes = path.read_bytes()
    if not raw_bytes:
        return "", None

    # Prefer strict UTF-8 / UTF-8-BOM first
    for enc in ("utf-8", "utf-8-sig"):
        try:
            return raw_bytes.decode(enc), None
        except UnicodeDecodeError:
            continue

    # Detect non-UTF-8 encoding cleanly
    detected_enc: str | None = None
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(raw_bytes).best()
        if best is not None and best.encoding:
            detected_enc = best.encoding
    except Exception:
        detected_enc = None

    candidates: list[str] = []
    cjk_or_utf16 = {"utf_16", "utf-16", "utf_16_le", "utf_16_be", "gb18030", "gbk", "gb2312", "big5", "shift_jis", "cp932", "euc_jp", "euc_kr"}
    if detected_enc and detected_enc.lower().replace("-", "_") in cjk_or_utf16:
        candidates.append(detected_enc)
    for fallback in ("cp1252", "latin-1", "gb18030"):
        if fallback not in candidates:
            candidates.append(fallback)
    if detected_enc and detected_enc not in candidates:
        candidates.append(detected_enc)

    for enc in candidates:
        try:
            text = raw_bytes.decode(enc)
            warning = f"Non-UTF-8 file decoded as {enc}; convert to UTF-8 for best portability."
            logger.warning("%s: %s", path.name, warning)
            return text, warning
        except UnicodeDecodeError:
            continue

    warning = "File could not be cleanly decoded; fell back to UTF-8 with replacement characters."
    logger.warning("%s: %s", path.name, warning)
    return raw_bytes.decode("utf-8", errors="replace"), warning


def split_text_file(
    path: Path,
    *,
    max_chunk_chars: int | None = 1800,
    overlap_chars: int = 200,
    tags: tuple[str, ...] = (),
    content_hash: str = "",
) -> list[Chunk]:
    raw, _warning = read_text_with_encoding(path)
    raw = raw.strip()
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
