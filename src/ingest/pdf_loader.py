"""Page- and paragraph-aware PDF chunker using pypdf with line-wrap reflow."""

from __future__ import annotations

import contextlib
import hashlib
import io
import logging
import re
import warnings
from pathlib import Path

from pypdf import PdfReader

from src.chunking.types import Chunk

_LIST_ITEM_RE = re.compile(r"^(?:[-*•▪◦‣–—]\s+|\(?\d+[.)]\s+|[A-Za-z][.)]\s+)")
_HEADING_LIKE_RE = re.compile(
    r"^(?:(?:\d+\.)+\s+\S+|(?:Chapter|Section|Part|Appendix)\s+\d+|\S.{0,60}:)$"
)
_SENTENCE_END_CHARS = frozenset(".!?。！？;；")


def _is_cjk_char(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef"


def reflow_pdf_text(raw: str) -> str:
    """Rejoin hard-wrapped PDF lines into clean paragraphs while preserving structure.

    Handles:
    - De-hyphenating split English words across line breaks (inter-\nception -> interception).
    - Rejoining wrapped Latin lines with a single space and CJK lines without spurious spaces.
    - Preserving blank lines, bullet/numbered list items, and standalone headings.
    """
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")

    paragraphs: list[str] = []
    buf: list[str] = []

    def _flush() -> None:
        if not buf:
            return
        merged = buf[0]
        for nxt in buf[1:]:
            if merged.endswith("-") and len(merged) >= 2 and merged[-2].isalpha() and nxt and nxt[0].islower():
                merged = merged[:-1] + nxt
            elif merged and nxt and (_is_cjk_char(merged[-1]) or _is_cjk_char(nxt[0])):
                merged = merged + nxt
            else:
                merged = merged + " " + nxt
        paragraphs.append(merged)
        buf.clear()

    for line in raw_lines:
        stripped = re.sub(r"[ \t]+", " ", line).strip()
        if not stripped:
            _flush()
            continue

        if _LIST_ITEM_RE.match(stripped):
            _flush()
            buf.append(stripped)
            continue

        if not buf:
            buf.append(stripped)
            if _HEADING_LIKE_RE.match(stripped) and not stripped.endswith(tuple(_SENTENCE_END_CHARS)):
                _flush()
            continue

        prev = buf[-1]
        if (
            len(buf) == 1
            and len(prev) <= 64
            and prev[-1] not in _SENTENCE_END_CHARS
            and prev[-1] not in ",，、;:"
            and _HEADING_LIKE_RE.match(prev)
        ):
            _flush()
            buf.append(stripped)
            continue

        if prev[-1] in _SENTENCE_END_CHARS and _HEADING_LIKE_RE.match(stripped):
            _flush()
            buf.append(stripped)
            continue

        buf.append(stripped)

    _flush()
    return "\n\n".join(paragraphs)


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


@contextlib.contextmanager
def _silence_pypdf_noise():
    """Suppress pypdf's noisy logger and stderr warnings on malformed/corrupt PDFs."""
    pypdf_logger = logging.getLogger("pypdf")
    prev_level = pypdf_logger.level
    pypdf_logger.setLevel(logging.CRITICAL)
    stderr_buf = io.StringIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with contextlib.redirect_stderr(stderr_buf):
            try:
                yield
            finally:
                pypdf_logger.setLevel(prev_level)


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
        with _silence_pypdf_noise():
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
            with _silence_pypdf_noise():
                raw = (page.extract_text() or "").strip()
        except Exception:
            continue
        if not raw:
            continue
        reflowed = reflow_pdf_text(raw)
        if not reflowed:
            continue
        parts = _split_paragraphs_with_overlap(reflowed, max_chars=limit, overlap_chars=overlap_chars)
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
