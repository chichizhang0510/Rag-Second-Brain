"""High-fidelity PDF parser (PyMuPDF4LLM default, optional Docling extra, pypdf fallback)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import logging
import re
import warnings
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pypdf import PdfReader

from src.chunking.ast_chunker import ChunkerConfig, chunk_markdown_to_records
from src.chunking.types import Chunk
from src.contracts import ChunkRecord
from src.ingest.paths import sanitize_ingest_message

logger = logging.getLogger(__name__)

PDFParserName = Literal["pymupdf4llm", "docling", "pypdf"]

_LIST_ITEM_RE = re.compile(r"^(?:[-*•▪◦‣–—]\s+|\(?\d+[.)]\s+|[A-Za-z][.)]\s+)")
_HEADING_LIKE_RE = re.compile(
    r"^(?:(?:\d+\.)+\s+\S+|(?:Chapter|Section|Part|Appendix)\s+\d+|\S.{0,60}:)$"
)
_PAGE_NUM_RE = re.compile(r"^(?:page\s+\d+(?:\s+of\s+\d+)?|[-–—]?\s*\d+\s*[-–—]?|\d+\s*/\s*\d+)$", re.IGNORECASE)
_SENTENCE_END_CHARS = frozenset(".!?。！？;；")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])\s*")
_BOLD_HEADING_RE = re.compile(r"^(#{1,6})\s+\*\*(.+?)\*\*\s*$", re.MULTILINE)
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
    "put", "place", "set", "check", "restart", "open", "connect", "configure",
})
_CJK_PROSE_MARKERS = ("是", "为", "有", "在", "会", "能", "可以", "需要", "说明", "表示", "使用", "如果", "当", "将", "把", "被")


@dataclass(frozen=True, slots=True)
class ParsedPDFPage:
    """Single parsed PDF page represented as clean structured Markdown."""

    page_number: int
    title: str
    markdown: str
    parser_used: str


def _is_cjk_char(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef"


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def is_pdf_heading_line(line: str) -> bool:
    """Return True if a standalone PDF line looks like a page title, running header, or section subheading."""
    s = re.sub(r"[ \t]+", " ", line).strip()
    if not s:
        return False
    if _PAGE_NUM_RE.match(s):
        return True
    if s[-1] in _SENTENCE_END_CHARS or s[-1] in ",，、-–—":
        return False
    if _HEADING_LIKE_RE.match(s):
        return True
    if _has_cjk(s):
        if re.match(r"^(?:第[一二三四五六七八九十百\d]+[章节部分篇]|\d+(?:\.\d+)+\s+|[一二三四五六七八九十]+、)", s):
            return True
        if len(s) <= 16 and not any(m in s for m in _CJK_PROSE_MARKERS) and not any(ch in s for ch in "。！？，、；："):
            return True
        return False
    words = s.split()
    if len(words) < 2 or len(words) > 12 or len(s) > 85:
        return False
    low_words = [re.sub(r"^[^a-zA-Z0-9]+|[^a-zA-Z0-9]+$", "", w).lower() for w in words]
    if any(w in _COMMON_PROSE_VERBS for w in low_words):
        return False
    content_words = [w for w, lw in zip(words, low_words, strict=True) if lw and lw not in _TITLE_SMALL_WORDS]
    if not content_words:
        return False
    cap_or_num = sum(
        1
        for w in content_words
        if re.sub(r"^[^a-zA-Z0-9]+", "", w)[:1].isupper()
        or re.sub(r"^[^a-zA-Z0-9]+", "", w)[:1].isdigit()
    )
    if (cap_or_num / len(content_words)) >= 0.75:
        return True
    if (
        2 <= len(words) <= 5
        and len(s) <= 42
        and words[0][:1].isupper()
        and low_words[0] not in {"it", "this", "that", "they", "we", "you", "he", "she", "if", "when", "while", "because", "although", "however", "therefore", "also", "then", "there", "here"}
        and not any(ch in s for ch in ".,;:!?()")
    ):
        return True
    return False


def reflow_pdf_text(
    raw: str,
    *,
    strip_headers: bool = False,
    running_headers: frozenset[str] = frozenset(),
) -> str:
    """Rejoin hard-wrapped PDF lines into clean paragraphs while preserving structure."""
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

        if buf and buf[-1][-1:] in _SENTENCE_END_CHARS and len(buf[-1]) < 68:
            _flush()

        buf.append(stripped)

    _flush()
    return "\n\n".join(paragraphs)


def _detect_running_headers(page_texts: list[str]) -> frozenset[str]:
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
    for ln in raw.splitlines()[:5]:
        s = re.sub(r"[ \t]+", " ", ln).strip()
        if not s or _PAGE_NUM_RE.match(s) or s.lower() in running_headers:
            continue
        if s.startswith("#"):
            return re.sub(r"^#{1,6}\s+", "", s).strip("* ").strip()
        if is_pdf_heading_line(s):
            return s
        break
    return ""


@contextlib.contextmanager
def _silence_pdf_noise():
    """Suppress noisy stdout/stderr warnings from pypdf or pymupdf4llm OCR hints."""
    pypdf_logger = logging.getLogger("pypdf")
    prev_level = pypdf_logger.level
    pypdf_logger.setLevel(logging.CRITICAL)
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            try:
                yield
            finally:
                pypdf_logger.setLevel(prev_level)


def _clean_pymupdf_markdown(md_text: str) -> str:
    """Normalize PyMuPDF4LLM Markdown output (clean bold headings, trim trailing spaces)."""
    cleaned = _BOLD_HEADING_RE.sub(r"\1 \2", md_text)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _promote_standalone_subheadings(md_text: str) -> str:
    """Promote standalone PDF subheading lines into Markdown headings so AST chunker separates them cleanly."""
    out_lines: list[str] = []
    lines = md_text.splitlines()
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("|") or s.startswith("```") or _LIST_ITEM_RE.match(s):
            out_lines.append(line)
            continue
        prev_blank = i == 0 or not lines[i - 1].strip()
        next_blank = i + 1 == len(lines) or not lines[i + 1].strip()
        if (prev_blank or next_blank) and is_pdf_heading_line(s):
            out_lines.append(f"## {s}")
        else:
            out_lines.append(line)
    return "\n".join(out_lines)


def _parse_with_pymupdf4llm(path: Path) -> list[ParsedPDFPage]:
    with _silence_pdf_noise():
        import pymupdf4llm

        raw_pages = pymupdf4llm.to_markdown(str(path), page_chunks=True)

    pages: list[ParsedPDFPage] = []
    for idx, item in enumerate(raw_pages, start=1):
        md_raw = str(item.get("text", "") if isinstance(item, dict) else "").strip()
        if not md_raw:
            continue
        meta = item.get("metadata", {}) if isinstance(item, dict) else {}
        page_num = int(meta.get("page_number") or meta.get("page") or idx)
        md_clean = _promote_standalone_subheadings(_clean_pymupdf_markdown(md_raw))
        title = _extract_page_heading(md_clean, frozenset())
        pages.append(
            ParsedPDFPage(
                page_number=page_num,
                title=title,
                markdown=md_clean,
                parser_used="pymupdf4llm",
            )
        )
    return pages


def _parse_with_docling(path: Path) -> list[ParsedPDFPage]:
    try:
        from docling.document_converter import DocumentConverter
    except ImportError as exc:
        raise ImportError(
            "Docling PDF parser is an optional extra. Install with: pip install 'rag-second-brain[docling]'"
        ) from exc

    converter = DocumentConverter()
    result = converter.convert(str(path))
    md_text = result.document.export_to_markdown().strip()
    if not md_text:
        return []
    title = _extract_page_heading(md_text, frozenset())
    return [ParsedPDFPage(page_number=1, title=title, markdown=md_text, parser_used="docling")]


def _parse_with_pypdf(path: Path) -> list[ParsedPDFPage]:
    try:
        with _silence_pdf_noise():
            reader = PdfReader(str(path))
            raw_pages_obj = list(reader.pages)
    except Exception as exc:
        raise ValueError(f"Unreadable or corrupt PDF ({path.name}): {exc}") from exc

    raw_pages: list[str] = []
    for page in raw_pages_obj:
        try:
            with _silence_pdf_noise():
                raw_pages.append((page.extract_text() or "").strip())
        except Exception:
            raw_pages.append("")

    running_headers = _detect_running_headers(raw_pages)
    pages: list[ParsedPDFPage] = []
    for page_num, raw in enumerate(raw_pages, start=1):
        if not raw:
            continue
        title = _extract_page_heading(raw, running_headers)
        reflowed = reflow_pdf_text(raw, strip_headers=True, running_headers=running_headers)
        if not reflowed:
            reflowed = reflow_pdf_text(raw, strip_headers=False, running_headers=running_headers)
        if not reflowed:
            continue
        md = f"# {title}\n\n{reflowed}" if title else reflowed
        pages.append(
            ParsedPDFPage(
                page_number=page_num,
                title=title,
                markdown=md,
                parser_used="pypdf",
            )
        )
    return pages


@contextlib.contextmanager
def _relative_pdf_errors(path: Path, rel_path: str | None = None) -> Iterator[None]:
    try:
        yield
    except Exception as exc:
        message = str(exc)
        if rel_path is None:
            sanitized = sanitize_ingest_message(message, path.parent, path)
        else:
            sanitized = message
            for candidate in sorted({str(path), str(path.absolute())}, key=len, reverse=True):
                sanitized = sanitized.replace(candidate, rel_path)
            sanitized = sanitize_ingest_message(sanitized, None)
        if sanitized == message:
            raise
        if isinstance(exc, ValueError):
            raise ValueError(sanitized) from exc
        if isinstance(exc, ImportError):
            raise ImportError(sanitized) from exc
        raise RuntimeError(sanitized) from exc


def parse_pdf_pages(
    path: Path,
    *,
    parser: str = "pymupdf4llm",
) -> list[ParsedPDFPage]:
    """Parse a PDF into structured Markdown pages using PyMuPDF4LLM (default), Docling, or pypdf."""
    with _relative_pdf_errors(path):
        return _parse_pdf_pages(path, parser=parser)


def _parse_pdf_pages(
    path: Path,
    *,
    parser: str = "pymupdf4llm",
) -> list[ParsedPDFPage]:
    choice = parser.strip().lower()
    if choice == "docling":
        return _parse_with_docling(path)
    if choice == "pypdf":
        return _parse_with_pypdf(path)
    if choice == "pymupdf4llm":
        try:
            return _parse_with_pymupdf4llm(path)
        except ImportError:
            logger.warning("pymupdf4llm not installed; falling back to pypdf for %s", path.name)
            return _parse_with_pypdf(path)
        except Exception as exc:
            # Verify whether the file is genuinely corrupt via pypdf fallback
            try:
                return _parse_with_pypdf(path)
            except Exception:
                raise ValueError(f"Unreadable or corrupt PDF ({path.name}): {exc}") from exc
    raise ValueError(f"Unknown PDF parser: {parser!r} (expected 'pymupdf4llm', 'docling', or 'pypdf')")


def split_pdf_to_chunk_records(
    path: Path,
    *,
    rel_path: str | None = None,
    doc_sha8: str | None = None,
    parser: str = "pymupdf4llm",
    config: ChunkerConfig | None = None,
    tags: tuple[str, ...] = (),
) -> list[ChunkRecord]:
    """Parse a PDF and emit parent-child ChunkRecords with page numbers and contextual headers."""
    with _relative_pdf_errors(path, rel_path):
        pages = _parse_pdf_pages(path, parser=parser)
    if not pages:
        return []
    sha8 = doc_sha8 or hashlib.sha256(path.read_bytes()).hexdigest()[:8]
    rel = rel_path or path.name
    records: list[ChunkRecord] = []
    parent_offset = 0
    for page in pages:
        page_recs = chunk_markdown_to_records(
            page.markdown,
            source=path.name,
            rel_path=rel,
            file_type="pdf",
            doc_sha8=sha8,
            page_number=page.page_number,
            line_offset=page.page_number,
            tags=tags,
            config=config,
            parent_idx_start=parent_offset,
        )
        parent_ids = {r.parent_id for r in page_recs}
        parent_offset += max(1, len(parent_ids))
        records.extend(page_recs)
    return records


def _split_oversized_paragraph(para: str, max_chars: int) -> list[str]:
    sents = [s.strip() for s in _SENTENCE_SPLIT_RE.split(para) if s.strip()]
    if len(sents) <= 1:
        words = para.split()
        if len(words) <= 1:
            return [para[i : i + max_chars] for i in range(0, len(para), max_chars)]
        out: list[str] = []
        buf = ""
        for w in words:
            cand = f"{buf} {w}".strip() if buf else w
            if len(cand) <= max_chars:
                buf = cand
            else:
                if buf:
                    out.append(buf)
                buf = w
        if buf:
            out.append(buf)
        return out
    out = []
    buf = ""
    for sent in sents:
        cand = f"{buf} {sent}".strip() if buf else sent
        if len(cand) <= max_chars:
            buf = cand
        else:
            if buf:
                out.append(buf)
            buf = sent
    if buf:
        out.append(buf)
    return out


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
            buf_sents = [s.strip() for s in _SENTENCE_SPLIT_RE.split(buf) if s.strip()]
            tail = buf_sents[-1] if (overlap_chars > 0 and buf_sents and len(buf_sents[-1]) <= overlap_chars * 2) else ""
            buf = f"{tail}\n\n{para}".strip() if tail and len(tail) + len(para) + 2 <= max_chars else para
        else:
            parts.extend(_split_oversized_paragraph(para, max_chars))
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
    parser: str = "pymupdf4llm",
    rel_path: str | None = None,
) -> list[Chunk]:
    """Extract text from each page of a PDF and produce legacy page-attributed Chunks."""
    with _relative_pdf_errors(path, rel_path):
        pages = _parse_pdf_pages(path, parser=parser)
    source = path.name
    stem = path.stem
    limit = max_chunk_chars if max_chunk_chars and max_chunk_chars > 0 else 1800
    chunks: list[Chunk] = []

    for page in pages:
        # Strip leading heading lines from legacy prose body while keeping title in heading_path
        raw_lns = page.markdown.splitlines()
        first_body = 0
        while first_body < len(raw_lns):
            st = raw_lns[first_body].strip()
            if not st or st.startswith("#"):
                first_body += 1
            else:
                break
        body = "\n".join(raw_lns[first_body:]).strip() or page.markdown
        heading = f"Page {page.page_number} — {page.title}" if page.title else f"Page {page.page_number}"
        heading_path = f"{source} > {heading}"
        parts = _split_paragraphs_with_overlap(body, max_chars=limit, overlap_chars=overlap_chars)
        for part_idx, part in enumerate(parts, start=1):
            suffix = f"-p{part_idx}" if len(parts) > 1 else ""
            chunk_id = f"{stem}-page-{page.page_number}{suffix}"
            chunks.append(
                Chunk(
                    chunk_id=chunk_id,
                    source=source,
                    heading=heading,
                    heading_path=heading_path,
                    text=part,
                    start_line=page.page_number,
                    end_line=page.page_number,
                    file_type="pdf",
                    tags=tags,
                    page=page.page_number,
                    content_hash=content_hash or hashlib.sha256(part.encode("utf-8")).hexdigest()[:16],
                )
            )
    return chunks
