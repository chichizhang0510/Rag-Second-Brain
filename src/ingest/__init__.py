"""Document ingestion pipeline (Markdown, PDF via PyMuPDF4LLM/Docling/pypdf, plain text)."""

from src.ingest.frontmatter import FrontmatterResult, parse_frontmatter
from src.ingest.pdf_loader import (
    ParsedPDFPage,
    parse_pdf_pages,
    split_pdf_file,
    split_pdf_to_chunk_records,
)
from src.ingest.pipeline import (
    SUPPORTED_EXTENSIONS,
    EncodingWarning,
    IngestedDocument,
    SkippedFile,
    compute_file_sha256,
    count_unsupported_files,
    ingest_directory,
    ingest_directory_records,
    ingest_directory_with_errors,
    ingest_file,
    ingest_file_records,
    iter_supported_files,
)

__all__ = [
    "EncodingWarning",
    "FrontmatterResult",
    "IngestedDocument",
    "ParsedPDFPage",
    "SUPPORTED_EXTENSIONS",
    "SkippedFile",
    "compute_file_sha256",
    "count_unsupported_files",
    "ingest_directory",
    "ingest_directory_records",
    "ingest_directory_with_errors",
    "ingest_file",
    "ingest_file_records",
    "iter_supported_files",
    "parse_frontmatter",
    "parse_pdf_pages",
    "split_pdf_file",
    "split_pdf_to_chunk_records",
]
