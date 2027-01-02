"""Stateful scanner for fenced code blocks and ATX headings (``#``–``###``).

Each H1–H3 opens its own retrieval section (nested headings are first-class
chunks, not swallowed into a parent H1 slab). Heading titles are prefixed into
chunk text so generation sees the section label. Lines before the first heading
are kept as a preamble chunk.
"""

from __future__ import annotations

import re

from src.chunking.chunk_build import (
    apply_heading_to_stack,
    chunks_from_raw_section,
    heading_path,
)
from src.chunking.types import Chunk

HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_PREAMBLE = "<preamble>"


class MarkdownSplitter:
    """Fence toggles, ATX headings (1–3), section boundaries, body buffer."""

    __slots__ = (
        "source",
        "stem",
        "max_chunk_chars",
        "_chunks",
        "in_fence",
        "heading_stack",
        "section_start_level",
        "section_title_line",
        "body_lines",
        "first_body_line",
        "last_body_line",
        "_has_any_heading",
        "display_heading",
        "display_path",
        "preamble_lines",
        "preamble_first_line",
        "preamble_last_line",
    )

    def __init__(self, source: str, stem: str, max_chunk_chars: int | None) -> None:
        self.source = source
        self.stem = stem
        self.max_chunk_chars = max_chunk_chars

        self._chunks: list[Chunk] = []
        self.in_fence = False

        self.heading_stack: list[tuple[int, str]] = []
        self.section_start_level: int | None = None
        self.section_title_line: int | None = None

        self.body_lines: list[str] = []
        self.first_body_line: int | None = None
        self.last_body_line: int | None = None

        self._has_any_heading = False
        self.display_heading = ""
        self.display_path = source

        self.preamble_lines: list[str] = []
        self.preamble_first_line: int | None = None
        self.preamble_last_line: int | None = None

    @property
    def chunks(self) -> list[Chunk]:
        return self._chunks

    @property
    def has_any_heading(self) -> bool:
        return self._has_any_heading

    @staticmethod
    def is_fence_boundary(line: str) -> bool:
        return line.lstrip().startswith("```")

    @staticmethod
    def heading_level(line: str) -> int | None:
        match = HEADING_RE.match(line)
        if match:
            return len(match.group(1))
        return None

    @staticmethod
    def strip_heading_title(line: str) -> str:
        match = HEADING_RE.match(line)
        if match:
            return match.group(2).strip()
        return ""

    def process_line(self, line_no: int, line: str) -> None:
        if MarkdownSplitter.is_fence_boundary(line):
            self._on_fence_boundary(line_no, line)
            return
        if self.in_fence:
            self._on_line_inside_fence(line_no, line)
            return

        level = MarkdownSplitter.heading_level(line)
        if level is not None:
            self._on_heading_line(line_no, level, MarkdownSplitter.strip_heading_title(line))
            return

        self._on_plain_line_outside_fence(line_no, line)

    def finalize_heading_document(self) -> None:
        """Flush preamble (if any) and the open section when the file has headings."""
        if self._has_any_heading:
            self._flush_preamble()
            if self._has_open_section():
                self._flush_open_section()

    def _on_fence_boundary(self, line_no: int, line: str) -> None:
        self._append_body_line(line_no, line)
        self.in_fence = not self.in_fence

    def _on_line_inside_fence(self, line_no: int, line: str) -> None:
        self._append_body_line(line_no, line)

    def _on_heading_line(self, line_no: int, level: int, title: str) -> None:
        was_first = not self._has_any_heading
        self._has_any_heading = True
        if was_first:
            self._flush_preamble()
        if self._should_close_before_heading(level):
            self._flush_open_section()

        apply_heading_to_stack(self.heading_stack, level, title)
        self.display_heading = title
        self.display_path = heading_path(self.source, self.heading_stack)

        if self._should_reset_section_counters(level):
            self._start_new_section(line_no, level)

    def _should_close_before_heading(self, new_level: int) -> bool:
        _ = new_level
        return self._has_open_section()

    def _should_reset_section_counters(self, new_level: int) -> bool:
        _ = new_level
        return True

    def _start_new_section(self, line_no: int, level: int) -> None:
        self.section_start_level = level
        self.section_title_line = line_no
        self._clear_body_buffer()

    def _flush_open_section(self) -> None:
        if not self._has_open_section():
            return

        body = "\n".join(self.body_lines)
        if self.display_heading:
            raw_text = f"{self.display_heading}\n\n{body}".rstrip()
        else:
            raw_text = body

        if self.first_body_line is not None and self.last_body_line is not None:
            start_line = self.first_body_line
            end_line = self.last_body_line
        else:
            stl = self.section_title_line
            assert stl is not None
            start_line = stl
            end_line = stl

        self._chunks.extend(
            chunks_from_raw_section(
                stem=self.stem,
                source=self.source,
                display_heading=self.display_heading,
                display_path=self.display_path,
                raw_text=raw_text,
                start_line=start_line,
                end_line=end_line,
                max_chunk_chars=self.max_chunk_chars,
            )
        )

        self._clear_body_buffer()
        self.section_start_level = None
        self.section_title_line = None

    def _flush_preamble(self) -> None:
        if not self.preamble_lines:
            return
        text = "\n".join(self.preamble_lines).rstrip()
        if not text.strip():
            self.preamble_lines.clear()
            self.preamble_first_line = None
            self.preamble_last_line = None
            return
        start = self.preamble_first_line or 1
        end = self.preamble_last_line or start
        self._chunks.extend(
            chunks_from_raw_section(
                stem=self.stem,
                source=self.source,
                display_heading=_PREAMBLE,
                display_path=f"{self.source} > {_PREAMBLE}",
                raw_text=text,
                start_line=start,
                end_line=end,
                max_chunk_chars=self.max_chunk_chars,
            )
        )
        self.preamble_lines.clear()
        self.preamble_first_line = None
        self.preamble_last_line = None

    def _clear_body_buffer(self) -> None:
        self.body_lines.clear()
        self.first_body_line = None
        self.last_body_line = None

    def _on_plain_line_outside_fence(self, line_no: int, line: str) -> None:
        self._append_body_line(line_no, line)

    def _has_open_section(self) -> bool:
        return self.section_title_line is not None

    def _append_body_line(self, line_no: int, line: str) -> None:
        if not self._has_open_section():
            if not self._has_any_heading:
                self.preamble_lines.append(line)
                if self.preamble_first_line is None:
                    self.preamble_first_line = line_no
                self.preamble_last_line = line_no
            return

        self.body_lines.append(line)
        if self.first_body_line is None:
            self.first_body_line = line_no
        self.last_body_line = line_no
