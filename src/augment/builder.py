"""Build chat messages and citation metadata from retrieval hits."""

from __future__ import annotations

from src.augment.formatter import format_hit
from src.augment.templates import (
    SYSTEM_NO_CONTEXT_EN,
    SYSTEM_NO_CONTEXT_ZH,
    SYSTEM_WITH_CONTEXT_EN,
    SYSTEM_WITH_CONTEXT_ZH,
)
from src.augment.types import AugmentOptions, Citation
from src.retrieve.types import RetrievalHit


def _truncate(text: str, limit: int, suffix: str) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut = max(0, limit - len(suffix))
    return text[:cut] + suffix


def _pick_system_text(has_context: bool, language: str) -> str:
    is_zh = language.lower().startswith("zh")
    if has_context:
        return SYSTEM_WITH_CONTEXT_ZH if is_zh else SYSTEM_WITH_CONTEXT_EN
    return SYSTEM_NO_CONTEXT_ZH if is_zh else SYSTEM_NO_CONTEXT_EN


def build_citations(hits: list[RetrievalHit]) -> list[Citation]:
    """Map 1-based context indices to chunk metadata."""
    return [
        Citation(
            index=i,
            chunk_id=hit.chunk_id,
            source=hit.source,
            heading_path=hit.heading_path,
            start_line=hit.start_line,
            end_line=hit.end_line,
            rel_path=hit.rel_path or hit.source,
        )
        for i, hit in enumerate(hits, start=1)
    ]


def build_context_section(hits: list[RetrievalHit], options: AugmentOptions) -> str:
    if not hits:
        return "## Retrieved context\n\n<no relevant context>\n"

    lines = ["## Retrieved context", ""]
    used = 0
    dropped = 0
    kept: list[RetrievalHit] = []

    for i, hit in enumerate(hits, start=1):
        clipped = _truncate(hit.text, options.max_chars_per_chunk, options.truncation_suffix)
        rendered = format_hit(
            RetrievalHit(
                chunk_id=hit.chunk_id,
                source=hit.source,
                heading=hit.heading,
                heading_path=hit.heading_path,
                text=clipped,
                score=hit.score,
                start_line=hit.start_line,
                end_line=hit.end_line,
                channels=hit.channels,
                file_type=hit.file_type,
                tags=hit.tags,
                page=hit.page,
                rel_path=hit.rel_path,
            ),
            i,
            include_score=options.include_score_in_context,
        )
        plus = len(rendered) + 2
        if used + plus > options.max_total_context_chars:
            dropped += 1
            continue
        lines.append(rendered)
        lines.append("")
        used += plus
        kept.append(hit)

    if dropped:
        lines.append(f"... ({dropped} hits omitted due to context budget)")
        lines.append("")

    _ = kept
    return "\n".join(lines)


def build_messages(
    hits: list[RetrievalHit],
    user_question: str,
    options: AugmentOptions | None = None,
) -> list[dict[str, str]]:
    options = options or AugmentOptions()
    context = build_context_section(hits, options)
    system_text = _pick_system_text(bool(hits), options.language)
    user_content = f"{context}\n## Question\n\n{user_question.strip()}"
    return [
        {"role": "system", "content": system_text},
        {"role": "user", "content": user_content},
    ]


def build_augmented(
    hits: list[RetrievalHit],
    user_question: str,
    options: AugmentOptions | None = None,
) -> tuple[list[dict[str, str]], list[Citation]]:
    """Return messages plus citation table aligned to context indices."""
    options = options or AugmentOptions()
    messages = build_messages(hits, user_question, options)
    return messages, build_citations(hits)
