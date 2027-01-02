"""Markdown and HTML sanitization for clean extractive answers and source snippets."""

from __future__ import annotations

import re

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_BOLD_ITALIC_RE = re.compile(r"(\*\*|__)(.*?)\1")
_ITALIC_RE = re.compile(r"(?<!\w)\*([^\s*][^*]*?)\*(?!\w)")
_LINE_PREFIX_RE = re.compile(r"^\s*(?:>\s*)+|^\s*#{1,6}\s+|^\s*[-*+]\s+|^\s*\d+[.)]\s+")
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:-]+\|[\s|:-]*$")
_MULTI_SPACE_RE = re.compile(r"[ \t]+")


def clean_line(line: str) -> str:
    """Strip Markdown and HTML formatting from a single line of text."""
    s = line.strip()
    if not s or _TABLE_SEP_RE.match(s) or s.startswith("```"):
        return ""
    s = _MD_IMAGE_RE.sub("", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _HTML_TAG_RE.sub(" ", s)
    s = _LINE_PREFIX_RE.sub("", s)
    # Strip repeated blockquote/heading prefixes if nested (e.g., "> # Heading")
    s = _LINE_PREFIX_RE.sub("", s)
    s = _BOLD_ITALIC_RE.sub(r"\2", s)
    s = _ITALIC_RE.sub(r"\1", s)
    s = _INLINE_CODE_RE.sub(r"\1", s)
    if s.startswith("|") and s.endswith("|"):
        cells = [c.strip() for c in s.strip("|").split("|") if c.strip()]
        s = " — ".join(cells)
    s = _MULTI_SPACE_RE.sub(" ", s).strip()
    return s


def clean_text_for_display(text: str, *, max_chars: int | None = None) -> str:
    """Produce clean, readable plain text from Markdown/HTML chunk bodies."""
    no_fences = _CODE_FENCE_RE.sub(" [code block] ", text)
    cleaned_lines: list[str] = []
    for raw in no_fences.splitlines():
        line = clean_line(raw)
        if line:
            cleaned_lines.append(line)
    out = "\n".join(cleaned_lines)
    if max_chars is not None and len(out) > max_chars:
        out = out[: max_chars - 1].rstrip() + "…"
    return out


def is_meaningful_body(text: str) -> bool:
    """Return False for heading-only or near-empty chunks that carry no real information."""
    cleaned = clean_text_for_display(text)
    non_ws = re.sub(r"\s+", "", cleaned)
    return len(non_ws) >= 15
