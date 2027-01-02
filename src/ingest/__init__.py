"""Multi-format document ingestion (Markdown, PDF, plain text)."""

from src.ingest.frontmatter import FrontmatterResult, parse_frontmatter
from src.ingest.pipeline import (
    SUPPORTED_EXTENSIONS,
    IngestedDocument,
    compute_file_sha256,
    ingest_directory,
    ingest_file,
    iter_supported_files,
)

__all__ = [
    "FrontmatterResult",
    "IngestedDocument",
    "SUPPORTED_EXTENSIONS",
    "compute_file_sha256",
    "ingest_directory",
    "ingest_file",
    "iter_supported_files",
    "parse_frontmatter",
]
