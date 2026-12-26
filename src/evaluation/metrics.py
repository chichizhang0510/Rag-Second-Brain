"""Retrieval and groundedness metrics."""

from __future__ import annotations

import re


_CITE_RE = re.compile(r"\[(\d+)\]")


def recall_at_k(relevant_ids: set[str], retrieved_ids: list[str], k: int) -> float:
    """Fraction of relevant ids found in the top-k retrieved ids."""
    if not relevant_ids:
        return 0.0
    top = set(retrieved_ids[: max(0, k)])
    return len(relevant_ids & top) / len(relevant_ids)


def mean_reciprocal_rank(relevant_ids: set[str], retrieved_ids: list[str]) -> float:
    """MRR for a single query: 1/rank of first relevant hit (0 if none)."""
    if not relevant_ids:
        return 0.0
    for rank, chunk_id in enumerate(retrieved_ids, start=1):
        if chunk_id in relevant_ids:
            return 1.0 / rank
    return 0.0


def extract_citation_indices(answer: str) -> list[int]:
    return [int(m) for m in _CITE_RE.findall(answer)]


def groundedness_score(
    answer: str,
    *,
    valid_indices: set[int],
    require_citation_when_context: bool = True,
) -> float:
    """Score in [0, 1]: cited indices must be subset of valid context indices.

    - No citations + empty valid set → 1.0 (correct refusal path).
    - No citations + non-empty context → 0.0 if require_citation_when_context.
    - Any invented citation index → 0.0.
    - Otherwise → 1.0.
    """
    cited = extract_citation_indices(answer)
    if not cited:
        if not valid_indices:
            return 1.0
        return 0.0 if require_citation_when_context else 1.0
    if not set(cited).issubset(valid_indices):
        return 0.0
    return 1.0
