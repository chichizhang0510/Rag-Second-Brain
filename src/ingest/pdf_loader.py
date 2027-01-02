"""Page- and paragraph-aware PDF chunker using pypdf with line-wrap reflow and header stripping."""

from __future__ import annotations

import contextlib
import hashlib
import io
import logging
import re
import warnings
from collections import Counter
from pathlib import Path

from pypdf import PdfReader

from src.chunking.types import Chunk

_LIST_ITEM_RE = re.compile(r"^(?:[-*•▪◦‣–—]\s+|\(?\d+[.)]\s+|[A-Za-z][.)]\s+)")
_HEADING_LIKE_RE = re.compile(
    r"^(?:(?:\d+\.)+\s+\S+|(?:Chapter|Section|Part|Appendix)\s+\d+|\S.{0,60}:)$"
)
_PAGE_NUM_RE = re.compile(r"^(?:page\s+\d+(?:\s+of\s+\d+)?|[-–—]?\s*\d+\s*[-–—]?|\d+\s*/\s*\d+)$", re.IGNORECASE)
_SENTENCE_END_CHARS = frozenset(".!?。！？;；")
_TITLE_SMALL_WORDS = frozenset({
    "a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "nor",
    "of", "on", "or", "per", "the", "to", "via", "vs", "vs.", "with",
})
_COMMON_PROSE_VERBS = frozenset({
    "is", "are", "was", "were", "be", "been", "has", "have", "had",
    "can", "could", "may", "might", "must", "should", "will", "would",
    "does", "do", "did", "uses", "use", "prevents", "mitigates", "carries",
    "carry", "requires", "stores", "permits", "tracks", "provides", "enables",
    "allows", "avoids", "generates", "reduces", "keeps", "maps", "runs",
})


def _is_cjk_char(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef"


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def is_pdf_heading_line(line: str) -> bool:
    """Return True if a standalone PDF line looks like a page title, running header, or section heading."""
    s = re.sub(r"[ \t]+", " ", line).strip()
    if not s:
        return False
    if _PAGE_NUM_RE.match(s):
        return True
    if s[-1] in _SENTENCE_END_CHARS or s[-1] in ",，、":
        return False
    if _HEADING_LIKE_RE.match(s):
        return True
    if _has_cjk(s):
        if re.match(r"^(?:第[一二三四五六七八九十百\d]+[章节部分篇]|\d+(?:\.\d+)+\s+|[一二三四五六七八九十]+、)", s):
            return True
        return False
    words = s.split()
    if len(words) < 2 or len(words) > 12 or len(s) > 85:
        return False
    low_words = [re.sub(r"^[^a-zA-Z0-9]+|[^a-zA-Z0-9]+$", "", w).lower() for w in words]
    if any(w in _COMMON_PROSE_VERBS for w in low_words):
        return False
    # Check title-case ratio on non-small words
    content_words = [w for w, lw in zip(words, low_words, strict=True) if lw and lw not in _TITLE_SMALL_WORDS]
    if not content_words:
        return False
    cap_or_num = sum(
        1
        for w in content_words
        if re.sub(r"^[^a-zA-Z0-9]+", "", w)[:1].isupper()
        or re.sub(r"^[^a-zA-Z0-9]+", "", w)[:1].isdigit()
    )
    return (cap_or_num / len(content_words)) >= 0.75


def reflow_pdf_text(
    raw: str,
    *,
    strip_headers: bool = False,
    running_headers: frozenset[str] = frozenset(),
) -> str:
    """Rejoin hard-wrapped PDF lines into clean paragraphs while preserving structure.

    Handles:
    - De-hyphenating split English words across line breaks (inter-\nception -> interception).
    - Rejoining wrapped Latin lines with a single space and CJK lines without spurious spaces.
    - Separating (or stripping when strip_headers=True) standalone PDF page titles, running headers,
      and section headings so they are never glued onto the start of prose sentences.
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

        if _PAGE_NUM_RE.match(stripped) or stripped.lower() in running_headers:
            _flush()
            continue

        if is_pdf_heading_line(stripped):
            _flush()
            if not strip_headers:
                paragraphs.append(stripped)
            continue

        if _LIST_ITEM_RE.match(stripped):
            _flush()
            buf.append(stripped)
            continue

        buf.append(stripped)

    _flush()
    return "\n\n".join(paragraphs)


def _detect_running_headers(page_texts: list[str]) -> frozenset[str]:
    """Identify lines repeated at the top or bottom of >= 2 pages of a PDF."""
    if len(page_texts) < 2:
        return frozenset()
    edge_counts: Counter[str] = Counter()
    for raw in page_texts:
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines() if ln.strip()]
        if not lines:
            continue
        candidates = {lines[0].lower()}
        if len(lines) > 1:
            candidates.add(lines[-1].lower())
        for c in candidates:
            if len(c) <= 100:
                edge_counts[c] += 1
    return frozenset(line for line, cnt in edge_counts.items() if cnt >= 2)


def _extract_page_heading(raw: str, running_headers: frozenset[str]) -> str:
    """Return the first meaningful section title on a PDF page, if any."""
    for ln in raw.splitlines()[:5]:
        s = re.sub(r"[ \t]+", " ", ln).strip()
        if not s or _PAGE_NUM_RE.match(s) or s.lower() in running_headers:
            continue
        if is_pdf_heading_line(s):
            return s
        break
    return ""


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

    raw_pages: list[str] = []
    for page in pages:
        try:
            with _silence_pypdf_noise():
                raw_pages.append((page.extract_text() or "").strip())
        except Exception:
            raw_pages.append("")

    running_headers = _detect_running_headers(raw_pages)
    source = path.name
    stem = path.stem
    limit = max_chunk_chars if max_chunk_chars and max_chunk_chars > 0 else 1800
    chunks: list[Chunk] = []

    for page_num, raw in enumerate(raw_pages, start=1):
        if not raw:
            continue
        page_title = _extract_page_heading(raw, running_headers)
        reflowed = reflow_pdf_text(raw, strip_headers=True, running_headers=running_headers)
        if not reflowed:
            # Fallback if page only had heading-like text
            reflowed = reflow_pdf_text(raw, strip_headers=False, running_headers=running_headers)
        if not reflowed:
            continue
        heading = f"Page {page_num} — {page_title}" if page_title else f"Page {page_num}"
        heading_path = f"{source} > {heading}"
        parts = _split_paragraphs_with_overlap(reflowed, max_chars=limit, overlap_chars=overlap_chars)
        for part_idx, part in enumerate(parts, start=1):
            suffix = f"-p{part_idx}" if len(parts) > 1 else ""
            chunk_id = f"{stem}-page-{page_num}{suffix}"
            chunks.append(
                Chunk(
                    chunk_id=chunk_id,
                    source=source,
                    heading=heading,
                    heading_path=heading_path,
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
