from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AugmentOptions:
    """Config knobs for message construction."""

    max_chars_per_chunk: int = 3000
    max_total_context_chars: int = 12000
    truncation_suffix: str = "\n...[truncated]"
    language: str = "en"  # "zh" or "en"
    include_score_in_context: bool = False
    require_citations: bool = True


@dataclass(frozen=True)
class Citation:
    """Grounded pointer from an answer back to a retrieved chunk."""

    index: int
    chunk_id: str
    source: str
    heading_path: str
    start_line: int = 0
    end_line: int = 0
    rel_path: str = ""
