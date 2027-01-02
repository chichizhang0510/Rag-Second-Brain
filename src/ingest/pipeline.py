"""Unified multi-format document ingestion with SHA-256 content hashing."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, replace
from pathlib import Path

from src.chunking.chunk_build import append_no_heading_chunks
from src.chunking.markdown_splitter import MarkdownSplitter
from src.chunking.types import Chunk
from src.ingest.frontmatter import parse_frontmatter
from src.ingest.pdf_loader import split_pdf_file
from src.ingest.text_loader import read_text_with_encoding, split_text_file

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".md", ".markdown", ".pdf", ".txt"})


@dataclass(frozen=True)
class IngestedDocument:
    rel_path: str
    abs_path: Path
    sha256: str
    mtime: float
    file_type: str
    tags: tuple[str, ...]
    chunks: list[Chunk]
    encoding_warning: str | None = None


@dataclass(frozen=True)
class SkippedFile:
    rel_path: str
    reason: str


@dataclass(frozen=True)
class EncodingWarning:
    rel_path: str
    warning: str


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def iter_supported_files(kb_dir: Path) -> list[Path]:
    if not kb_dir.is_dir():
        raise FileNotFoundError(f"Knowledge base directory not found: {kb_dir}")
    paths = [
        p
        for p in kb_dir.rglob("*")
        if p.is_file()
        and p.suffix.lower() in SUPPORTED_EXTENSIONS
        and not any(part.startswith(".") for part in p.relative_to(kb_dir).parts)
    ]
    return sorted(paths)


def count_unsupported_files(kb_dir: Path) -> int:
    """Count non-hidden files under kb_dir whose extension is not supported."""
    if not kb_dir.is_dir():
        return 0
    return sum(
        1
        for p in kb_dir.rglob("*")
        if p.is_file()
        and p.suffix.lower() not in SUPPORTED_EXTENSIONS
        and not any(part.startswith(".") for part in p.relative_to(kb_dir).parts)
    )


def _split_markdown_with_metadata(
    path: Path,
    *,
    max_chunk_chars: int | None,
    file_sha: str,
) -> tuple[tuple[str, ...], list[Chunk], str | None]:
    raw, enc_warning = read_text_with_encoding(path)
    fm = parse_frontmatter(raw)
    lines = fm.body.splitlines()
    if not lines:
        return fm.tags, [], enc_warning

    splitter = MarkdownSplitter(source=path.name, stem=path.stem, max_chunk_chars=max_chunk_chars)
    for offset, line in enumerate(lines):
        splitter.process_line(fm.body_start_line + offset, line)
    splitter.finalize_heading_document()

    if not splitter.has_any_heading and lines:
        append_no_heading_chunks(
            splitter.chunks,
            no_heading_tag="<no heading>",
            stem=path.stem,
            source=path.name,
            lines=lines,
            max_chunk_chars=max_chunk_chars,
        )

    enriched = [
        Chunk(
            chunk_id=c.chunk_id,
            source=c.source,
            heading=c.heading,
            heading_path=c.heading_path,
            text=c.text,
            start_line=c.start_line,
            end_line=c.end_line,
            file_type="md",
            tags=fm.tags,
            page=None,
            content_hash=file_sha[:16],
        )
        for c in splitter.chunks
    ]
    return fm.tags, enriched, enc_warning


def ingest_file(
    path: Path,
    *,
    kb_dir: Path | None = None,
    max_chunk_chars: int | None = 1800,
    overlap_chars: int = 200,
) -> IngestedDocument:
    """Ingest a single Markdown, PDF, or text document."""
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported file extension: {suffix}")

    sha = compute_file_sha256(path)
    mtime = path.stat().st_mtime
    rel_path = path.relative_to(kb_dir).as_posix() if kb_dir is not None else path.name
    enc_warning: str | None = None

    if suffix in {".md", ".markdown"}:
        file_type = "md"
        tags, chunks, enc_warning = _split_markdown_with_metadata(
            path,
            max_chunk_chars=max_chunk_chars,
            file_sha=sha,
        )
    elif suffix == ".pdf":
        file_type = "pdf"
        tags = ()
        chunks = split_pdf_file(
            path,
            max_chunk_chars=max_chunk_chars,
            overlap_chars=overlap_chars,
            content_hash=sha[:16],
        )
    else:
        file_type = "txt"
        tags = ()
        _, enc_warning = read_text_with_encoding(path)
        chunks = split_text_file(
            path,
            max_chunk_chars=max_chunk_chars,
            overlap_chars=overlap_chars,
            content_hash=sha[:16],
        )

    chunks = [replace(c, rel_path=rel_path) for c in chunks]

    return IngestedDocument(
        rel_path=rel_path,
        abs_path=path.resolve(),
        sha256=sha,
        mtime=mtime,
        file_type=file_type,
        tags=tags,
        chunks=chunks,
        encoding_warning=enc_warning,
    )


def ingest_directory_with_errors(
    kb_dir: Path,
    *,
    max_chunk_chars: int | None = 1800,
    overlap_chars: int = 200,
) -> tuple[list[IngestedDocument], list[SkippedFile]]:
    """Ingest all supported files under kb_dir, skipping corrupt/unreadable files."""
    kb_dir = kb_dir.resolve()
    docs: list[IngestedDocument] = []
    skipped: list[SkippedFile] = []
    for path in iter_supported_files(kb_dir):
        rel = path.relative_to(kb_dir).as_posix()
        try:
            docs.append(
                ingest_file(
                    path,
                    kb_dir=kb_dir,
                    max_chunk_chars=max_chunk_chars,
                    overlap_chars=overlap_chars,
                )
            )
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("Skipping unreadable file %s: %s", rel, reason)
            skipped.append(SkippedFile(rel_path=rel, reason=reason))
    return docs, skipped


def ingest_directory(
    kb_dir: Path,
    *,
    max_chunk_chars: int | None = 1800,
    overlap_chars: int = 200,
) -> list[IngestedDocument]:
    """Ingest all supported files under kb_dir (resilient to corrupt files)."""
    docs, _skipped = ingest_directory_with_errors(
        kb_dir,
        max_chunk_chars=max_chunk_chars,
        overlap_chars=overlap_chars,
    )
    return docs
