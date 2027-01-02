"""Citation extraction, verification, and abstention detection."""

from __future__ import annotations

import re
from dataclasses import dataclass

_CITE_RE = re.compile(r"\[(\d+)\]")
_ABSTAIN_PATTERNS = (
    "i don't know",
    "do not have enough information",
    "don't have enough information",
    "insufficient information",
    "not enough information",
    "cannot answer",
    "not found in the knowledge base",
    "no relevant",
    "知识库中未找到",
    "没有足够",
    "无法从给定资料",
    "未在知识库中找到",
)


@dataclass(frozen=True)
class CitationVerification:
    cited_indices: tuple[int, ...]
    valid_indices: tuple[int, ...]
    invalid_indices: tuple[int, ...]
    is_abstention: bool
    citation_precision: float
    grounded: bool


def extract_citations(answer: str) -> list[int]:
    return [int(m) for m in _CITE_RE.findall(answer)]


def detect_abstention(answer: str) -> bool:
    lower = answer.lower()
    return any(pat in lower for pat in _ABSTAIN_PATTERNS)


def verify_citations(answer: str, *, num_sources: int) -> CitationVerification:
    """Verify that every inline [i] citation in answer references a valid retrieved source."""
    cited = extract_citations(answer)
    valid_set = set(range(1, max(0, num_sources) + 1))
    valid = [i for i in cited if i in valid_set]
    invalid = [i for i in cited if i not in valid_set]
    abstained = detect_abstention(answer)

    if not cited:
        precision = 1.0 if (num_sources == 0 or abstained) else 0.0
        grounded = num_sources == 0 or abstained
    else:
        precision = len(valid) / len(cited)
        grounded = len(invalid) == 0

    return CitationVerification(
        cited_indices=tuple(cited),
        valid_indices=tuple(valid),
        invalid_indices=tuple(invalid),
        is_abstention=abstained,
        citation_precision=precision,
        grounded=grounded,
    )


def renumber_citations(
    answer: str,
    num_sources: int,
    *,
    score_order: list[int] | None = None,
) -> tuple[str, list[int]]:
    """Renumber inline [k] citations in order of first appearance -> [1..n].

    Returns (renumbered_answer, new_order_1based) where new_order_1based[i]
    is the original 1-based source index that now sits at position i + 1.
    """
    valid_range = set(range(1, max(0, num_sources) + 1))
    seen: list[int] = []
    for idx in extract_citations(answer):
        if idx in valid_range and idx not in seen:
            seen.append(idx)

    remaining_base = score_order if score_order is not None else list(range(1, num_sources + 1))
    remaining = [i for i in remaining_base if i in valid_range and i not in seen]
    for i in range(1, num_sources + 1):
        if i not in seen and i not in remaining:
            remaining.append(i)

    new_order = seen + remaining
    old_to_new = {old_idx: new_idx for new_idx, old_idx in enumerate(new_order, start=1)}

    def _repl(m: re.Match[str]) -> str:
        old_idx = int(m.group(1))
        return f"[{old_to_new.get(old_idx, old_idx)}]"

    return _CITE_RE.sub(_repl, answer), new_order
