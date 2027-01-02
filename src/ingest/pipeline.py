"""Unified multi-format document ingestion with SHA-256 content hashing and Track A ChunkRecord support."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, replace
from pathlib import Path

from src.chunking.ast_chunker import (
    ChunkerConfig,
    chunk_markdown_to_records,
    chunk_records_to_legacy_chunks,
)
from src.chunking.chunk_build import append_no_heading_chunks
from src.chunking.markdown_splitter import MarkdownSplitter
from src.chunking.types import Chunk
from src.config.settings import get_settings
from src.contracts import ChunkRecord
from src.ingest.frontmatter import parse_frontmatter
from src.ingest.pdf_loader import split_pdf_file, split_pdf_to_chunk_records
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


def ingest_file_records(
    path: Path,
    *,
    kb_dir: Path | None = None,
    pdf_parser: str | None = None,
    chunker_config: ChunkerConfig | None = None,
) -> tuple[list[ChunkRecord], str | None]:
    """Track A primary API: ingest a Markdown, PDF, or text file into parent-child ChunkRecords."""
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported file extension: {suffix}")

    settings = get_settings()
    active_pdf_parser = pdf_parser or settings.pdf_parser
    cfg = chunker_config or ChunkerConfig(
        child_target_tokens=settings.child_target_tokens,
        child_overlap_tokens=settings.child_overlap_tokens,
        parent_max_tokens=settings.parent_max_tokens,
    )

    sha = compute_file_sha256(path)
    sha8 = sha[:8]
    rel_path = path.relative_to(kb_dir).as_posix() if kb_dir is not None else path.name

    if suffix in {".md", ".markdown"}:
        raw, enc_warning = read_text_with_encoding(path)
        fm = parse_frontmatter(raw)
        records = chunk_markdown_to_records(
            fm.body,
            source=path.name,
            rel_path=rel_path,
            file_type="md",
            doc_sha8=sha8,
            page_number=None,
            line_offset=fm.body_start_line,
            tags=fm.tags,
            config=cfg,
        )
        return records, enc_warning

    if suffix == ".pdf":
        records = split_pdf_to_chunk_records(
            path,
            rel_path=rel_path,
            doc_sha8=sha8,
            parser=active_pdf_parser,
            config=cfg,
            tags=(),
        )
        return records, None

    raw, enc_warning = read_text_with_encoding(path)
    records = chunk_markdown_to_records(
        raw,
        source=path.name,
        rel_path=rel_path,
        file_type="txt",
        doc_sha8=sha8,
        page_number=None,
        line_offset=1,
        tags=(),
        config=cfg,
    )
    return records, enc_warning


def ingest_directory_records(
    kb_dir: Path,
    *,
    pdf_parser: str | None = None,
    chunker_config: ChunkerConfig | None = None,
) -> tuple[list[ChunkRecord], list[SkippedFile], list[EncodingWarning]]:
    """Ingest all supported files under kb_dir into ChunkRecords, reporting skipped files & encoding warnings."""
    kb_dir = kb_dir.resolve()
    all_records: list[ChunkRecord] = []
    skipped: list[SkippedFile] = []
    warnings_out: list[EncodingWarning] = []

    for path in iter_supported_files(kb_dir):
        rel = path.relative_to(kb_dir).as_posix()
        try:
            recs, enc_warning = ingest_file_records(
                path,
                kb_dir=kb_dir,
                pdf_parser=pdf_parser,
                chunker_config=chunker_config,
            )
            all_records.extend(recs)
            if enc_warning:
                warnings_out.append(EncodingWarning(rel_path=rel, warning=enc_warning))
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("Skipping unreadable file %s: %s", rel, reason)
            skipped.append(SkippedFile(rel_path=rel, reason=reason))
    return all_records, skipped, warnings_out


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
    use_ast_chunker: bool | None = None,
    pdf_parser: str | None = None,
) -> IngestedDocument:
    """Ingest a single Markdown, PDF, or text document.

    When use_ast_chunker (or RAG_USE_AST_CHUNKER) is enabled, routes through the Track A
    AST parent-child chunker and converts ChunkRecords via the thin legacy adapter.
    """
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported file extension: {suffix}")

    settings = get_settings()
    ast_enabled = settings.use_ast_chunker if use_ast_chunker is None else use_ast_chunker
    active_pdf_parser = pdf_parser or settings.pdf_parser

    sha = compute_file_sha256(path)
    mtime = path.stat().st_mtime
    rel_path = path.relative_to(kb_dir).as_posix() if kb_dir is not None else path.name
    enc_warning: str | None = None

    if ast_enabled:
        records, enc_warning = ingest_file_records(
            path,
            kb_dir=kb_dir,
            pdf_parser=active_pdf_parser,
        )
        file_type = "md" if suffix in {".md", ".markdown"} else ("pdf" if suffix == ".pdf" else "txt")
        tags = records[0].tags if records else ()
        chunks = chunk_records_to_legacy_chunks(records)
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
            parser=active_pdf_parser,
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
    use_ast_chunker: bool | None = None,
    pdf_parser: str | None = None,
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
                    use_ast_chunker=use_ast_chunker,
                    pdf_parser=pdf_parser,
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
    use_ast_chunker: bool | None = None,
    pdf_parser: str | None = None,
) -> list[IngestedDocument]:
    """Ingest all supported files under kb_dir (resilient to corrupt files)."""
    docs, _skipped = ingest_directory_with_errors(
        kb_dir,
        max_chunk_chars=max_chunk_chars,
        overlap_chars=overlap_chars,
        use_ast_chunker=use_ast_chunker,
        pdf_parser=pdf_parser,
    )
    return docs
