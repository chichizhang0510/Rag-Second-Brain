"""Compatibility re-export; prefer ``src.chunking.markdown_splitter``."""

from src.chunking.markdown_splitter import HEADING_RE, MarkdownSplitter

__all__ = ["HEADING_RE", "MarkdownSplitter"]
