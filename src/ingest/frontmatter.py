"""Lightweight YAML frontmatter parser for Markdown notes."""

from __future__ import annotations

from dataclasses import dataclass

import yaml


@dataclass(frozen=True)
class FrontmatterResult:
    title: str | None
    tags: tuple[str, ...]
    body: str
    body_start_line: int  # 1-based line offset in original file


def parse_frontmatter(text: str) -> FrontmatterResult:
    """Extract optional leading YAML frontmatter delimited by --- lines."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return FrontmatterResult(title=None, tags=(), body=text, body_start_line=1)

    end_idx: int | None = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return FrontmatterResult(title=None, tags=(), body=text, body_start_line=1)

    yaml_block = "\n".join(lines[1:end_idx])
    try:
        parsed = yaml.safe_load(yaml_block)
    except yaml.YAMLError:
        return FrontmatterResult(title=None, tags=(), body=text, body_start_line=1)

    if not isinstance(parsed, dict):
        return FrontmatterResult(title=None, tags=(), body=text, body_start_line=1)

    raw_title = parsed.get("title")
    title = str(raw_title).strip() if raw_title else None

    raw_tags = parsed.get("tags")
    tags: list[str] = []
    if isinstance(raw_tags, list):
        tags = [str(t).strip().lower() for t in raw_tags if str(t).strip()]
    elif isinstance(raw_tags, str):
        tags = [t.strip().lower() for t in raw_tags.split(",") if t.strip()]

    body = "\n".join(lines[end_idx + 1 :])
    return FrontmatterResult(
        title=title,
        tags=tuple(dict.fromkeys(tags)),
        body=body,
        body_start_line=end_idx + 2,
    )
