"""Format a retrieval hit into a citation-ready context block."""

from __future__ import annotations

from src.retrieve.types import RetrievalHit


def format_hit(hit: RetrievalHit, idx: int, *, include_score: bool = False) -> str:
    """Format a hit with stable citation marker ``[n]`` and chunk_id."""
    header = (
        f"[{idx}] id={hit.chunk_id} | source={hit.source} | heading_path={hit.heading_path}"
    )
    if include_score:
        header += f" | score={hit.score:.4f}"
    if hit.start_line or hit.end_line:
        header += f" | lines={hit.start_line}-{hit.end_line}"
    return f"{header}\n\"\"\"\n{hit.text}\n\"\"\""
