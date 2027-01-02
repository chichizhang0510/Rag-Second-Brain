"""Text sanitization, sentence splitting, citation handling, and language helpers."""

from __future__ import annotations

import re
from typing import Literal

from src.augment.sanitize import clean_line
from src.ingest.pdf_loader import is_pdf_heading_line

_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>\s*", re.IGNORECASE)
_UNCLOSED_THINK_RE = re.compile(r"<think>[\s\S]*\Z", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"\`\`\`[a-zA-Z0-9_+-]*[\s\S]*?\`\`\`")
_STRAY_FENCE_RE = re.compile(r"\`\`\`[a-zA-Z0-9_+-]*")
_LATEX_DISPLAY_RE = re.compile(r"\$\$[\s\S]*?\$\$")
_LATEX_TEXT_RE = re.compile(r"\\(?:text|mathrm|mathbf|mathit|operatorname)\{([^{}]*)\}")
_LATEX_CMD_RE = re.compile(r"\\[a-zA-Z]+\*?")
_BROKEN_LEADING_LATEX_RE = re.compile(r"^[}\]\)\$\\]+\s*")
_MD_HEADING_RE = re.compile(r"^\s*#{1,6}\s+")
_METADATA_LINE_RE = re.compile(
    r"^\s*(?:tags|title|date|author|source|category|updated|created|aliases|slug|status)\s*[:：]",
    re.IGNORECASE,
)
_HR_OR_TABLE_SEP_RE = re.compile(r"^\s*(?:[-*_]{3,}|\|?[\s:-]+\|[\s|:-]*)\s*$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+•▪◦‣]\s+|\(?\d+[.)]\s+)")
_CITATION_TAG_RE = re.compile(r"\[(\d+)\]")

# Leading discourse connectors that should not open a standalone answer
_LEADING_CONNECTOR_RE = re.compile(
    r"^(?:"
    r"(?:however|moreover|furthermore|therefore|thus|additionally|also|similarly|consequently|"
    r"instead|meanwhile|nonetheless|nevertheless|in addition|on the other hand|as a result|"
    r"for example|for instance|besides)\s*[,，]\s*"
    r"|because\s+"
    r"|(?:然而|但是|不过|此外|另外|因此|所以|同时|例如|而且|并且)[，,：:\s]*"
    r")",
    re.IGNORECASE,
)

# Mid-word / truncated fragment starters (e.g., "个 4 位二进制...", "的链表", leading lowercase after truncation)
_MID_WORD_ZH_STARTER_RE = re.compile(
    r"^(?:个|的|了|着|过|地|得|们)\s*"
)
_DANGLING_END_RE = re.compile(
    r"\b(?:by|of|with|to|in|for|from|at|on|and|or|the|a|an|that|which|as|into|about|is|are|was|were|be|have|has|using|via)\s*[.!?]?\s*$",
    re.IGNORECASE,
)
_CJK_DANGLING_END_RE = re.compile(r"(?:的|了|和|与|在|对|把|被|将|为|于|以|及|或|由)\s*[。！？]?\s*$")

# Sentence-end matcher that keeps trailing [n] citations attached to their sentence
# and avoids splitting on decimals (0.75) or IPs (1.1.1.1).
_SENTENCE_END_RE = re.compile(
    r"(?:[.!?](?:\s*\[\d+\])*(?=\s+[A-Z\u4e00-\u9fff0-9(\"\']|\s*$)"
    r"|[。！？](?:\s*\[\d+\])*)"
)

def _split_by_sentence_end(text: str) -> list[str]:
    """Split text at sentence-ending punctuation while keeping trailing [n] citations attached."""
    marked = _SENTENCE_END_RE.sub(lambda m: m.group(0) + "<<<SENT>>>", text)
    return marked.split("<<<SENT>>>")

_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")


def has_cjk(text: str) -> bool:
    """Return True if text contains any CJK Unified Ideograph."""
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def detect_language(text: str) -> Literal["en", "zh", "mixed"]:
    """Detect whether text is primarily English, Chinese, or mixed."""
    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    latin_count = sum(1 for ch in text if ("a" <= ch.lower() <= "z"))
    if cjk_count == 0:
        return "en"
    if latin_count == 0:
        return "zh"
    ratio = cjk_count / max(1, cjk_count + latin_count)
    if ratio >= 0.45:
        return "zh"
    if ratio <= 0.15:
        return "en"
    return "mixed"


def strip_thinking(text: str) -> str:
    """Remove <think>...</think> blocks emitted by reasoning models such as qwen3."""
    cleaned = _THINK_BLOCK_RE.sub("", text)
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    return cleaned.strip()


def clean_latex_and_code(text: str) -> str:
    """Remove raw code fences and LaTeX command remnants while preserving readable math."""
    out = _CODE_FENCE_RE.sub(" ", text)
    out = _STRAY_FENCE_RE.sub(" ", out)
    # Replace \text{...} with inner content
    for _ in range(3):
        updated = _LATEX_TEXT_RE.sub(r"\1", out)
        if updated == out:
            break
        out = updated
    out = out.replace("$$", " ")
    for _cmd, _rep in (
        (r"\log", "log"),
        (r"\ln", "ln"),
        (r"\Omega", "Ω"),
        (r"\Theta", "Θ"),
        (r"\times", "×"),
        (r"\leq", "<="),
        (r"\geq", ">="),
        (r"\le", "<="),
        (r"\ge", ">="),
        (r"\neq", "!="),
    ):
        out = out.replace(_cmd, _rep)
    out = _LATEX_CMD_RE.sub(" ", out)
    out = re.sub(r"[{}]", "", out)
    out = _BROKEN_LEADING_LATEX_RE.sub("", out)
    out = re.sub(r"[\u2061\u2062\u2063\u200b\ufeff]", "", out)
    return _MULTI_SPACE_RE.sub(" ", out).strip()


def format_markdown_table_rows(lines: list[str]) -> list[str]:
    """Convert markdown table blocks into clean readable sentences instead of collapsed pipes."""
    result: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if "|" in line and not _HR_OR_TABLE_SEP_RE.match(line):
            # Look ahead to see if this is a markdown table header + separator
            if i + 1 < len(lines) and _HR_OR_TABLE_SEP_RE.match(lines[i + 1].strip()):
                headers = [c.strip() for c in line.strip("|").split("|")]
                i += 2
                while i < len(lines) and "|" in lines[i] and not _HR_OR_TABLE_SEP_RE.match(lines[i].strip()):
                    cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                    pairs = [
                        f"{h}: {c}"
                        for h, c in zip(headers, cells, strict=False)
                        if h and c
                    ]
                    if pairs:
                        result.append("; ".join(pairs) + ".")
                    i += 1
                continue
        result.append(lines[i])
        i += 1
    return result


def strip_leading_connector(text: str) -> str:
    """Remove leading discourse connectors (However, Because, 此外, etc.) and fix capitalization."""
    s = text.strip()
    m = _LEADING_CONNECTOR_RE.match(s)
    if not m:
        return s
    rest = s[m.end() :].strip()
    if not rest:
        return s
    if rest[0].islower():
        rest = rest[0].upper() + rest[1:]
    return rest


def is_mid_word_start(text: str) -> bool:
    """Return True if a sentence appears to start mid-word or mid-clause from truncation."""
    s = text.strip()
    if not s:
        return True
    if s[0] in "})],.;:，。；：、\\":
        return True
    if s[0].islower():
        # Allow legitimate technical identifiers like "eBPF", "iOS", "epoll", "k-means"
        first_word = s.split(None, 1)[0].rstrip(".,;:()")
        if first_word.lower() not in {"epoll", "ebpf", "ios", "macos", "http", "https", "p99", "p95", "p50", "k-means", "k-nn"}:
            return True
    if _MID_WORD_ZH_STARTER_RE.match(s):
        return True
    return False


def is_dangling_fragment(text: str) -> bool:
    """Return True if text is too short or ends with a dangling preposition/particle."""
    s = text.strip()
    if len(s) < 10:
        return True
    if s.endswith((":", "：")):
        return True
    if _DANGLING_END_RE.search(s) or _CJK_DANGLING_END_RE.search(s):
        return True
    return False


def strip_pdf_subheading_prefix(sentence: str, heading_path: str = "") -> str:
    """Remove leaked inline PDF subheadings at the start of a sentence (e.g., 'Mesh nodes Put each...')."""
    s = sentence.strip()
    if heading_path:
        leaf = heading_path.split(">")[-1].strip()
        if leaf and len(leaf) >= 3 and s.lower().startswith(leaf.lower() + " "):
            candidate = s[len(leaf) :].strip()
            # Only strip when remainder begins a fresh capitalized/CJK sentence (never when heading is the sentence subject)
            if candidate and len(candidate) >= 12 and (candidate[0].isupper() or has_cjk(candidate[0])):
                s = candidate
    # Pattern: Title Case 2-4 word subheading immediately followed by a capitalized sentence verb/pronoun
    m = re.match(
        r"^([A-Z][a-z]+(?:\s+[a-z][a-z0-9-]+){1,3})\s+((?:Put|Place|Use|Set|Keep|Ensure|Configure|If|When|Each|The|This|A|An|In|For|To)\b.+)$",
        s,
    )
    if m:
        prefix, rest = m.group(1), m.group(2)
        if not prefix.endswith((".", "!", "?", ":", ";")):
            return rest.strip()
    return s


def extract_clean_sentences(text: str, *, heading_path: str = "") -> list[str]:
    """Extract clean, complete, non-fragment sentences from raw Markdown/PDF passage text."""
    if not text or not text.strip():
        return []

    raw_lines = text.splitlines()
    # Filter out fenced code blocks line-by-line
    filtered_lines: list[str] = []
    in_code = False
    for line in raw_lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if not stripped:
            filtered_lines.append("")
            continue
        if _MD_HEADING_RE.match(stripped) or _METADATA_LINE_RE.match(stripped):
            continue
        if not stripped.startswith("|") and is_pdf_heading_line(stripped):
            continue
        filtered_lines.append(stripped)

    table_expanded = format_markdown_table_rows(filtered_lines)

    # Group into paragraphs so sentence boundaries respect blank lines and list items
    paragraphs: list[str] = []
    buf: list[str] = []
    for line in table_expanded:
        s = line.strip()
        if not s or _HR_OR_TABLE_SEP_RE.match(s):
            if buf:
                paragraphs.append(" ".join(buf))
                buf = []
            continue
        if _LIST_ITEM_RE.match(s):
            if buf:
                paragraphs.append(" ".join(buf))
                buf = []
            cleaned = clean_latex_and_code(clean_line(_LIST_ITEM_RE.sub("", s)))
            if cleaned:
                paragraphs.append(cleaned)
            continue
        cleaned = clean_latex_and_code(clean_line(s))
        if cleaned:
            buf.append(cleaned)
    if buf:
        paragraphs.append(" ".join(buf))

    sentences: list[str] = []
    seen: set[str] = set()
    for para in paragraphs:
        parts = split_sentences(para)
        for part in parts:
            cand = strip_pdf_subheading_prefix(part, heading_path=heading_path)
            cand = strip_leading_connector(cand)
            cand = _MULTI_SPACE_RE.sub(" ", cand).strip()
            if not cand or is_mid_word_start(cand) or is_dangling_fragment(cand):
                continue
            key = cand.lower()
            if key in seen:
                continue
            seen.add(key)
            sentences.append(cand)
    return sentences


def split_sentences(text: str) -> list[str]:
    """Split text into sentences preserving inline [n] citations and decimal numbers."""
    cleaned = text.strip()
    if not cleaned:
        return []
    # Split on newlines first so bulleted/multi-paragraph LLM output splits cleanly
    raw_chunks: list[str] = []
    for line in cleaned.splitlines():
        s = line.strip()
        if not s:
            continue
        s = _LIST_ITEM_RE.sub("", s).strip()
        if not s:
            continue
        parts = _split_by_sentence_end(s)
        for part in parts:
            p = part.strip()
            if p:
                raw_chunks.append(p)
    return raw_chunks


def extract_citation_indices(text: str) -> list[int]:
    """Return citation numbers [n] appearing in text in order of appearance."""
    return [int(m.group(1)) for m in _CITATION_TAG_RE.finditer(text)]


def strip_citations(text: str) -> str:
    """Remove all [n] citation markers from text."""
    return _MULTI_SPACE_RE.sub(" ", _CITATION_TAG_RE.sub("", text)).strip()


def renumber_citations_compact(
    answer: str,
    citations: list[dict[str, object]],
) -> tuple[str, tuple[dict[str, object], ...]]:
    """Renumber [n] citations continuously [1..K] by order of appearance and prune unused ones."""
    max_idx = len(citations)
    mapping: dict[int, int] = {}
    ordered_old: list[int] = []

    def _replace(match: re.Match[str]) -> str:
        old = int(match.group(1))
        if old < 1 or old > max_idx:
            return ""
        if old not in mapping:
            mapping[old] = len(ordered_old) + 1
            ordered_old.append(old)
        return f"[{mapping[old]}]"

    new_answer = _CITATION_TAG_RE.sub(_replace, answer)
    new_answer = _MULTI_SPACE_RE.sub(" ", new_answer).strip()

    new_citations: list[dict[str, object]] = []
    for new_num, old_num in enumerate(ordered_old, start=1):
        entry = dict(citations[old_num - 1])
        entry["index"] = new_num
        new_citations.append(entry)

    return new_answer, tuple(new_citations)


def abstain_message(lang: Literal["en", "zh", "mixed"]) -> str:
    """Return a clean, localized abstention message."""
    if lang == "zh":
        return "知识库中未找到足够依据回答该问题。"
    return "I could not find enough evidence in your notes to answer this question."


def ensure_terminal_punctuation(sentence: str) -> str:
    """Ensure a sentence ends cleanly with punctuation (before any trailing [n] tags)."""
    s = sentence.strip()
    if not s:
        return s
    m = re.search(r"((?:\s*\[\d+\])+)$", s)
    if m:
        body = s[: m.start()].rstrip()
        cites = m.group(1).strip()
        if body and body[-1] not in ".!?。！？":
            body += "。" if has_cjk(body) else "."
        return f"{body} {cites}"
    if s[-1] not in ".!?。！？":
        return s + ("。" if has_cjk(s) else ".")
    return s
