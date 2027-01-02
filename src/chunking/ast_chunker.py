"""AST-aware Markdown/LaTeX/table/code parent-child chunker emitting ChunkRecord."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from src.chunking.types import Chunk
from src.contracts import ChunkRecord

BlockKind = Literal["prose", "table", "code", "math", "list"]
ContentKind = Literal["prose", "table", "code", "math", "mixed"]

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_OPEN_RE = re.compile(r"^(?:\s*>\s*)*([`~]{3,})(.*)$")
_BQ_STRIP_RE = re.compile(r"^(?:\s*>\s*)*")
_TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:-]+\|[\s|:-]*$")
_LIST_START_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_PUNCT_RE = re.compile(r"[^\sA-Za-z0-9_\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
_INLINE_MATH_RE = re.compile(r"(?<!\$)\$(?!\$)[^$\n]+\$(?!\$)")

# Abbreviations that should not trigger sentence splits
_ABBREV_END_RE = re.compile(r"(?:e\.g|i\.e|etc|vs|Dr|Mr|Mrs|Ms|Prof|Fig|Eq|Sec|No)\.$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ChunkerConfig:
    """Configuration for the AST-aware parent-child chunker."""

    child_target_tokens: int = 350
    child_overlap_tokens: int = 50
    parent_max_tokens: int = 1100
    min_child_tokens: int = 24


@dataclass(frozen=True, slots=True)
class _BlockNode:
    kind: BlockKind
    text: str
    start_line: int
    end_line: int


@dataclass(slots=True)
class _SectionNode:
    level: int  # 0 for preamble/no-heading, 1..6 for ATX headings
    title: str
    heading_stack: tuple[tuple[int, str], ...]
    start_line: int
    end_line: int
    blocks: list[_BlockNode]


def estimate_tokens(text: str) -> int:
    """Fast, dependency-free bilingual token estimator (close to cl100k / Qwen BPE).

    - CJK ideographs/punctuation: ~1.0 token each
    - Latin/alphanumeric words: ceil(len(word) / 4) tokens each
    - Other punctuation/operators: ~0.5 tokens each
    """
    if not text:
        return 0
    cjk_count = len(_CJK_CHAR_RE.findall(text))
    word_tokens = sum(max(1, math.ceil(len(m.group(0)) / 4)) for m in _WORD_RE.finditer(text))
    punct_count = len(_PUNCT_RE.findall(text))
    return max(1, cjk_count + word_tokens + (punct_count + 1) // 2)


def _strip_heading_markdown(title: str) -> str:
    """Remove wrapping bold/italic/backtick markers from an extracted heading title."""
    s = title.strip().rstrip("#").strip()
    if len(s) >= 4 and ((s.startswith("**") and s.endswith("**")) or (s.startswith("__") and s.endswith("__"))):
        s = s[2:-2].strip()
    return s


def _parse_blocks(lines: list[str], line_offset: int) -> list[_BlockNode]:
    """Parse section body lines into atomic structural AST blocks.

    Atomic units that are never split mid-construct:
    - Fenced code blocks (``` or ~~~)
    - Display math blocks ($$...$$)
    - Markdown tables (contiguous |...| lines)
    - List items (with indented continuation lines)
    - Prose paragraphs
    """
    blocks: list[_BlockNode] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # 1. Fenced code block
        fence_m = _FENCE_OPEN_RE.match(line)
        if fence_m:
            fence_marker = fence_m.group(1)
            fence_char = fence_marker[0]
            fence_len = len(fence_marker)
            start = i
            buf = [line]
            i += 1
            while i < n:
                buf.append(lines[i])
                close_s = _BQ_STRIP_RE.sub("", lines[i]).strip()
                if close_s.startswith(fence_char * fence_len) and close_s.strip(fence_char).strip() == "":
                    i += 1
                    break
                i += 1
            blocks.append(
                _BlockNode(
                    kind="code",
                    text="\n".join(buf),
                    start_line=line_offset + start,
                    end_line=line_offset + i - 1,
                )
            )
            continue

        # 2. Display math block $$...$$
        if stripped.startswith("$$"):
            start = i
            if stripped.endswith("$$") and len(stripped) > 4:
                blocks.append(
                    _BlockNode(
                        kind="math",
                        text=line,
                        start_line=line_offset + start,
                        end_line=line_offset + start,
                    )
                )
                i += 1
                continue
            buf = [line]
            i += 1
            while i < n:
                buf.append(lines[i])
                if lines[i].strip().endswith("$$"):
                    i += 1
                    break
                i += 1
            blocks.append(
                _BlockNode(
                    kind="math",
                    text="\n".join(buf),
                    start_line=line_offset + start,
                    end_line=line_offset + i - 1,
                )
            )
            continue

        # 3. Markdown table
        if _TABLE_LINE_RE.match(line):
            start = i
            buf = [line]
            i += 1
            while i < n and _TABLE_LINE_RE.match(lines[i]):
                buf.append(lines[i])
                i += 1
            blocks.append(
                _BlockNode(
                    kind="table",
                    text="\n".join(buf),
                    start_line=line_offset + start,
                    end_line=line_offset + i - 1,
                )
            )
            continue

        # 4. List item (with indented continuation lines)
        if _LIST_START_RE.match(line):
            start = i
            buf = [line]
            i += 1
            while i < n:
                nxt = lines[i]
                nxt_s = nxt.strip()
                if (
                    not nxt_s
                    or _LIST_START_RE.match(nxt)
                    or _FENCE_OPEN_RE.match(nxt)
                    or nxt_s.startswith("$$")
                    or _TABLE_LINE_RE.match(nxt)
                ):
                    break
                if nxt.startswith(("  ", "\t")):
                    buf.append(nxt)
                    i += 1
                else:
                    break
            blocks.append(
                _BlockNode(
                    kind="list",
                    text="\n".join(buf),
                    start_line=line_offset + start,
                    end_line=line_offset + i - 1,
                )
            )
            continue

        # 5. Prose paragraph
        start = i
        buf = [line]
        i += 1
        while i < n:
            nxt = lines[i]
            nxt_s = nxt.strip()
            if (
                not nxt_s
                or _FENCE_OPEN_RE.match(nxt)
                or nxt_s.startswith("$$")
                or _TABLE_LINE_RE.match(nxt)
                or _LIST_START_RE.match(nxt)
            ):
                break
            buf.append(nxt)
            i += 1
        blocks.append(
            _BlockNode(
                kind="prose",
                text="\n".join(buf),
                start_line=line_offset + start,
                end_line=line_offset + i - 1,
            )
        )

    return blocks


def _parse_markdown_sections(text: str, *, line_offset: int = 1) -> list[_SectionNode]:
    """Parse Markdown text into hierarchical H1–H6 sections while respecting code fences."""
    lines = text.splitlines()
    if not lines:
        return []

    sections: list[_SectionNode] = []
    heading_stack: list[tuple[int, str]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    cur_level = 0
    cur_title = "<preamble>"
    cur_stack: tuple[tuple[int, str], ...] = ()
    cur_start_line = line_offset
    cur_body_start = line_offset
    cur_body_lines: list[str] = []
    saw_heading = False

    def _flush(end_line: int) -> None:
        blocks = _parse_blocks(cur_body_lines, cur_body_start)
        if not saw_heading and not blocks:
            return
        if saw_heading or blocks:
            sections.append(
                _SectionNode(
                    level=cur_level,
                    title=cur_title,
                    heading_stack=cur_stack,
                    start_line=cur_start_line,
                    end_line=max(cur_start_line, end_line),
                    blocks=blocks,
                )
            )

    for idx, line in enumerate(lines):
        abs_line = line_offset + idx
        if not in_fence:
            fm = _FENCE_OPEN_RE.match(line)
            if fm:
                in_fence = True
                fence_char = fm.group(1)[0]
                fence_len = len(fm.group(1))
                cur_body_lines.append(line)
                continue
        else:
            close_s = _BQ_STRIP_RE.sub("", line).strip()
            if close_s.startswith(fence_char * fence_len) and close_s.strip(fence_char).strip() == "":
                in_fence = False
            cur_body_lines.append(line)
            continue

        hm = _HEADING_RE.match(line)
        if hm:
            # Flush previous section (or preamble if non-empty)
            if saw_heading or any(ln.strip() for ln in cur_body_lines):
                _flush(abs_line - 1)
            saw_heading = True
            level = len(hm.group(1))
            title = _strip_heading_markdown(hm.group(2))
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, title))
            cur_level = level
            cur_title = title
            cur_stack = tuple(heading_stack)
            cur_start_line = abs_line
            cur_body_start = abs_line + 1
            cur_body_lines = []
            continue

        cur_body_lines.append(line)

    if not saw_heading:
        cur_title = "<no heading>"
    _flush(line_offset + len(lines) - 1)
    return sections


def _split_sentences_safe(text: str) -> list[str]:
    """Split prose into sentences without breaking inline $...$ math, decimals, abbreviations, or CJK words."""
    s = text.strip()
    if not s:
        return []

    # Protect inline math spans with placeholders so dots inside math never trigger splits
    math_spans: list[str] = []

    def _stash_math(m: re.Match[str]) -> str:
        math_spans.append(m.group(0))
        return f"\x00MATH{len(math_spans) - 1}\x00"

    protected = _INLINE_MATH_RE.sub(_stash_math, s)

    sentences: list[str] = []
    start = 0
    n = len(protected)
    i = 0
    while i < n:
        ch = protected[i]
        is_cjk_end = ch in "。！？"
        is_en_end = ch in ".!?" and (i + 1 == n or protected[i + 1].isspace())
        if is_cjk_end or is_en_end:
            # Skip decimal numbers like 0.75 or version numbers like 2.0
            if ch == "." and i > 0 and protected[i - 1].isdigit() and i + 1 < n and protected[i + 1].isdigit():
                i += 1
                continue
            cand = protected[start : i + 1].strip()
            if ch == "." and _ABBREV_END_RE.search(cand):
                i += 1
                continue
            if cand:
                sentences.append(cand)
            i += 1
            while i < n and protected[i].isspace():
                i += 1
            start = i
            continue
        i += 1

    tail = protected[start:].strip()
    if tail:
        sentences.append(tail)

    def _restore(seg: str) -> str:
        return re.sub(r"\x00MATH(\d+)\x00", lambda m: math_spans[int(m.group(1))], seg)

    return [_restore(seg) for seg in sentences]


def _split_oversized_prose(text: str, max_tokens: int) -> list[str]:
    """Split oversized prose strictly on sentence -> clause -> newline -> whitespace boundaries."""
    if estimate_tokens(text) <= max_tokens:
        return [text]

    sents = _split_sentences_safe(text)
    if len(sents) > 1:
        return _pack_text_units(sents, max_tokens=max_tokens, joiner=" ")

    # Single huge sentence: split on clause punctuation (;；,，) or newlines, never mid-CJK word
    clauses = [c.strip() for c in re.split(r"(?<=[;；，,])\s*|\n+", text) if c.strip()]
    if len(clauses) > 1:
        return _pack_text_units(clauses, max_tokens=max_tokens, joiner=" ")

    words = text.split()
    if len(words) > 1:
        return _pack_text_units(words, max_tokens=max_tokens, joiner=" ")

    # Truly unbreakable token: keep intact rather than cutting mid-word/mid-CJK
    return [text]


def _pack_text_units(units: list[str], *, max_tokens: int, joiner: str) -> list[str]:
    out: list[str] = []
    buf: list[str] = []
    buf_toks = 0
    for u in units:
        ut = estimate_tokens(u)
        if buf and buf_toks + ut > max_tokens:
            out.append(joiner.join(buf))
            buf = [u]
            buf_toks = ut
        else:
            buf.append(u)
            buf_toks += ut
    if buf:
        out.append(joiner.join(buf))
    return out


def _split_large_table(table_text: str, max_tokens: int) -> list[str]:
    """Keep tables atomic unless > 2x child budget; if huge, split on row boundaries repeating header."""
    if estimate_tokens(table_text) <= max_tokens * 2:
        return [table_text]
    lines = table_text.splitlines()
    if len(lines) <= 3:
        return [table_text]
    header_lines = lines[:2] if _TABLE_SEP_RE.match(lines[1]) else lines[:1]
    body_rows = lines[len(header_lines) :]
    header_str = "\n".join(header_lines)
    header_toks = estimate_tokens(header_str)

    parts: list[str] = []
    buf: list[str] = []
    buf_toks = header_toks
    for row in body_rows:
        rt = estimate_tokens(row)
        if buf and buf_toks + rt > max_tokens:
            parts.append(header_str + "\n" + "\n".join(buf))
            buf = [row]
            buf_toks = header_toks + rt
        else:
            buf.append(row)
            buf_toks += rt
    if buf:
        parts.append(header_str + "\n" + "\n".join(buf))
    return parts


def _classify_content_kind(kinds: Sequence[BlockKind], text: str) -> ContentKind:
    unique = set(kinds)
    has_prose_or_list = bool(unique & {"prose", "list"})
    special = unique - {"prose", "list"}
    if not special:
        if _INLINE_MATH_RE.search(text) and len(_INLINE_MATH_RE.findall(text)) >= 3:
            return "mixed"
        return "prose"
    if not has_prose_or_list and len(special) == 1:
        only = next(iter(special))
        if only == "code":
            return "code"
        if only == "table":
            return "table"
        if only == "math":
            return "math"
    return "mixed"


def _compute_sibling_headings(sections: list[_SectionNode]) -> list[tuple[str, ...]]:
    """Map each section to the titles of its sibling sections sharing the same parent heading path."""
    by_parent: dict[tuple[tuple[int, str], ...], list[str]] = {}
    for sec in sections:
        if not sec.heading_stack:
            continue
        parent_key = sec.heading_stack[:-1]
        by_parent.setdefault(parent_key, [])
        if sec.title not in by_parent[parent_key]:
            by_parent[parent_key].append(sec.title)

    siblings: list[tuple[str, ...]] = []
    for sec in sections:
        if not sec.heading_stack:
            siblings.append(())
            continue
        parent_key = sec.heading_stack[:-1]
        sibs = [t for t in by_parent.get(parent_key, []) if t != sec.title][:20]
        siblings.append(tuple(sibs))
    return siblings


@dataclass(slots=True)
class _ParentGroup:
    heading_path: str
    contextual_header: str
    sibling_headings: tuple[str, ...]
    start_line: int
    end_line: int
    blocks: list[_BlockNode]
    parent_text: str


def _render_section_blocks(sec: _SectionNode, *, include_title: bool) -> list[_BlockNode]:
    out: list[_BlockNode] = []
    if include_title and sec.level > 0 and sec.title and sec.title not in {"<preamble>", "<no heading>"}:
        prefix = "#" * sec.level
        out.append(
            _BlockNode(
                kind="prose",
                text=f"{prefix} {sec.title}",
                start_line=sec.start_line,
                end_line=sec.start_line,
            )
        )
    out.extend(sec.blocks)
    return out


def _group_into_parents(
    sections: list[_SectionNode],
    siblings: list[tuple[str, ...]],
    *,
    source: str,
    rel_path: str,
    page_number: int | None,
    parent_max_tokens: int,
) -> list[_ParentGroup]:
    """Group H1–H6 sections into H2/H3 parent chunks (each <= parent_max_tokens)."""
    if not sections:
        return []

    def _make_header(stack: tuple[tuple[int, str], ...], title: str) -> tuple[str, str]:
        if stack:
            trail = " > ".join(t for _, t in stack)
            hpath = f"{source} > {trail}"
            ctx = f"Document: {rel_path} | Section: {trail}"
        else:
            hpath = f"{source} > {title}"
            ctx = f"Document: {rel_path}"
        if page_number is not None:
            ctx = f"{ctx} | Page: {page_number}"
        return hpath, ctx

    parents: list[_ParentGroup] = []

    def _emit_parent(
        stack: tuple[tuple[int, str], ...],
        title: str,
        sibs: tuple[str, ...],
        blocks: list[_BlockNode],
        s_line: int,
        e_line: int,
    ) -> None:
        if not blocks:
            return
        hpath, ctx = _make_header(stack, title)
        full_text = "\n\n".join(b.text for b in blocks).strip()
        if not full_text:
            return
        if estimate_tokens(full_text) <= parent_max_tokens:
            parents.append(
                _ParentGroup(
                    heading_path=hpath,
                    contextual_header=ctx,
                    sibling_headings=sibs,
                    start_line=s_line,
                    end_line=e_line,
                    blocks=blocks,
                    parent_text=full_text,
                )
            )
            return

        # Split oversized parent cleanly on block (or sentence for oversized prose) boundaries
        norm_blocks: list[_BlockNode] = []
        for blk in blocks:
            if blk.kind in {"prose", "list"} and estimate_tokens(blk.text) > parent_max_tokens:
                for piece in _split_oversized_prose(blk.text, parent_max_tokens):
                    norm_blocks.append(_BlockNode(kind=blk.kind, text=piece, start_line=blk.start_line, end_line=blk.end_line))
            else:
                norm_blocks.append(blk)

        buf: list[_BlockNode] = []
        buf_toks = 0
        for blk in norm_blocks:
            bt = estimate_tokens(blk.text)
            if buf and buf_toks + bt > parent_max_tokens:
                ptxt = "\n\n".join(b.text for b in buf).strip()
                parents.append(
                    _ParentGroup(
                        heading_path=hpath,
                        contextual_header=ctx,
                        sibling_headings=sibs,
                        start_line=buf[0].start_line,
                        end_line=buf[-1].end_line,
                        blocks=list(buf),
                        parent_text=ptxt,
                    )
                )
                buf = [blk]
                buf_toks = bt
            else:
                buf.append(blk)
                buf_toks += bt
        if buf:
            ptxt = "\n\n".join(b.text for b in buf).strip()
            parents.append(
                _ParentGroup(
                    heading_path=hpath,
                    contextual_header=ctx,
                    sibling_headings=sibs,
                    start_line=buf[0].start_line,
                    end_line=buf[-1].end_line,
                    blocks=list(buf),
                    parent_text=ptxt,
                )
            )

    # Walk sections: H2/H3 anchors absorb deeper H4–H6 subsections if they fit within parent_max_tokens;
    # otherwise H4–H6 subsections become their own focused parent chunks with full heading_path.
    i = 0
    n = len(sections)
    while i < n:
        sec = sections[i]
        sibs = siblings[i]
        sec_blocks = _render_section_blocks(sec, include_title=False)

        # If this section has no body blocks at all (e.g. an H1/H2 container immediately followed by H3), skip empty shell
        if not sec_blocks:
            i += 1
            continue

        # Check if an H2/H3 section has immediately following H4-H6 children that fit together
        if sec.level in {2, 3}:
            merged_blocks = list(sec_blocks)
            merged_end = sec.end_line
            merged_toks = sum(estimate_tokens(b.text) for b in merged_blocks)
            j = i + 1
            while j < n and sections[j].level > sec.level:
                sub = sections[j]
                sub_blocks = _render_section_blocks(sub, include_title=True)
                sub_toks = sum(estimate_tokens(b.text) for b in sub_blocks)
                if merged_toks + sub_toks <= parent_max_tokens:
                    merged_blocks.extend(sub_blocks)
                    merged_toks += sub_toks
                    merged_end = sub.end_line
                    j += 1
                else:
                    break
            _emit_parent(sec.heading_stack, sec.title, sibs, merged_blocks, sec.start_line, merged_end)
            i = j
            continue

        _emit_parent(sec.heading_stack, sec.title, sibs, sec_blocks, sec.start_line, sec.end_line)
        i += 1

    return parents


def _extract_overlap_prefix(prev_blocks: list[_BlockNode], overlap_tokens: int) -> str:
    """Extract clean trailing overlap (whole sentences or blocks, never mid-word/mid-CJK)."""
    if overlap_tokens <= 0 or not prev_blocks:
        return ""
    last = prev_blocks[-1]
    if last.kind in {"code", "table", "math"}:
        # Don't duplicate huge code/table/math blocks as overlap
        return ""
    sents = _split_sentences_safe(last.text)
    if not sents:
        return ""
    picked: list[str] = []
    toks = 0
    for sent in reversed(sents):
        st = estimate_tokens(sent)
        if picked and toks + st > overlap_tokens:
            break
        if not picked and st > overlap_tokens * 2:
            # Single sentence far exceeds overlap budget; skip rather than cutting mid-sentence
            return ""
        picked.append(sent)
        toks += st
        if toks >= overlap_tokens:
            break
    picked.reverse()
    return " ".join(picked).strip()


def _split_parent_into_children(
    parent: _ParentGroup,
    *,
    doc_sha8: str,
    parent_idx: int,
    rel_path: str,
    file_type: Literal["md", "txt", "pdf"],
    page_number: int | None,
    tags: tuple[str, ...],
    config: ChunkerConfig,
) -> list[ChunkRecord]:
    """Split a parent group into child ChunkRecords (~350 tokens, ~50 token clean overlap)."""
    # Expand any oversized individual prose/table blocks into clean sub-blocks first
    expanded: list[_BlockNode] = []
    for blk in parent.blocks:
        bt = estimate_tokens(blk.text)
        if bt <= config.child_target_tokens:
            expanded.append(blk)
        elif blk.kind in {"code", "math"}:
            # Atomic code & display math blocks are kept intact
            expanded.append(blk)
        elif blk.kind == "table":
            for piece in _split_large_table(blk.text, config.child_target_tokens):
                expanded.append(_BlockNode(kind="table", text=piece, start_line=blk.start_line, end_line=blk.end_line))
        else:
            for piece in _split_oversized_prose(blk.text, config.child_target_tokens):
                expanded.append(_BlockNode(kind=blk.kind, text=piece, start_line=blk.start_line, end_line=blk.end_line))

    # Pack expanded blocks into child groups
    child_groups: list[list[_BlockNode]] = []
    buf: list[_BlockNode] = []
    buf_toks = 0
    for blk in expanded:
        bt = estimate_tokens(blk.text)
        if buf and buf_toks + bt > config.child_target_tokens:
            child_groups.append(buf)
            buf = [blk]
            buf_toks = bt
        else:
            buf.append(blk)
            buf_toks += bt
    if buf:
        child_groups.append(buf)

    parent_id = f"{doc_sha8}:{parent_idx}"
    records: list[ChunkRecord] = []
    for child_idx, grp in enumerate(child_groups):
        grp_is_atomic_only = all(b.kind in {"code", "table", "math"} for b in grp)
        overlap = (
            _extract_overlap_prefix(child_groups[child_idx - 1], config.child_overlap_tokens)
            if (child_idx > 0 and not grp_is_atomic_only)
            else ""
        )
        body_text = "\n\n".join(b.text for b in grp).strip()
        if overlap and not body_text.startswith(overlap):
            child_text = f"{overlap}\n\n{body_text}"
        else:
            child_text = body_text

        content_kind = _classify_content_kind([b.kind for b in grp], child_text)
        records.append(
            ChunkRecord(
                chunk_id=f"{doc_sha8}:{parent_idx}:{child_idx}",
                parent_id=parent_id,
                rel_path=rel_path,
                file_type=file_type,
                heading_path=parent.heading_path,
                contextual_header=parent.contextual_header,
                text=child_text,
                parent_text=parent.parent_text,
                sibling_headings=parent.sibling_headings,
                content_kind=content_kind,
                page_number=page_number,
                start_line=grp[0].start_line,
                end_line=grp[-1].end_line,
                tags=tags,
            )
        )
    return records


def chunk_markdown_to_records(
    text: str,
    *,
    source: str,
    rel_path: str,
    file_type: Literal["md", "txt", "pdf"] = "md",
    doc_sha8: str | None = None,
    page_number: int | None = None,
    line_offset: int = 1,
    tags: tuple[str, ...] = (),
    config: ChunkerConfig | None = None,
    parent_idx_start: int = 0,
) -> list[ChunkRecord]:
    """Chunk Markdown (or Markdown-converted PDF/text) into parent-child ChunkRecords."""
    cfg = config or ChunkerConfig()
    if not text.strip():
        return []
    sha8 = doc_sha8 or hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    sections = _parse_markdown_sections(text, line_offset=line_offset)
    if not sections:
        return []
    siblings = _compute_sibling_headings(sections)
    parents = _group_into_parents(
        sections,
        siblings,
        source=source,
        rel_path=rel_path,
        page_number=page_number,
        parent_max_tokens=cfg.parent_max_tokens,
    )
    records: list[ChunkRecord] = []
    for p_offset, parent in enumerate(parents):
        records.extend(
            _split_parent_into_children(
                parent,
                doc_sha8=sha8,
                parent_idx=parent_idx_start + p_offset,
                rel_path=rel_path,
                file_type=file_type,
                page_number=page_number,
                tags=tags,
                config=cfg,
            )
        )
    return records


def chunk_records_to_legacy_chunks(records: Sequence[ChunkRecord]) -> list[Chunk]:
    """Thin adapter converting Track A ChunkRecords to legacy Chunk objects for backwards compatibility."""
    out: list[Chunk] = []
    for rec in records:
        parts = [p.strip() for p in rec.heading_path.split(">")]
        source = parts[0] if parts else rec.rel_path
        heading = parts[-1] if len(parts) > 1 else source
        out.append(
            Chunk(
                chunk_id=rec.chunk_id,
                source=source,
                heading=heading,
                heading_path=rec.heading_path,
                text=rec.text,
                start_line=rec.start_line,
                end_line=rec.end_line,
                file_type=rec.file_type,
                tags=rec.tags,
                page=rec.page_number,
                rel_path=rec.rel_path,
                content_hash=rec.chunk_id.split(":")[0],
            )
        )
    return out
