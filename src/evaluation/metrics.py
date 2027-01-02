"""Retrieval, ranking (nDCG/MRR/Recall), citation faithfulness, and latency metrics."""

from __future__ import annotations

import math
import re

from src.augment.citations import detect_abstention, verify_citations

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


def ndcg_at_k(relevant_ids: set[str], retrieved_ids: list[str], k: int) -> float:
    """Binary-relevance Normalized Discounted Cumulative Gain at rank k."""
    if not relevant_ids or k <= 0:
        return 0.0
    dcg = 0.0
    for rank, chunk_id in enumerate(retrieved_ids[:k], start=1):
        if chunk_id in relevant_ids:
            dcg += 1.0 / math.log2(rank + 1)
    ideal_hits = min(len(relevant_ids), k)
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    return dcg / idcg if idcg > 0 else 0.0


def extract_citation_indices(answer: str) -> list[int]:
    return [int(m) for m in _CITE_RE.findall(answer)]


def citation_precision(answer: str, *, valid_indices: set[int]) -> float:
    """Fraction of inline [i] citations in answer that belong to valid_indices."""
    cited = extract_citation_indices(answer)
    if not cited:
        return 1.0 if (not valid_indices or detect_abstention(answer)) else 0.0
    return sum(1 for i in cited if i in valid_indices) / len(cited)


def groundedness_score(
    answer: str,
    *,
    valid_indices: set[int],
    require_citation_when_context: bool = True,
) -> float:
    """Score in [0, 1]: cited indices must be subset of valid context indices."""
    cited = extract_citation_indices(answer)
    if not cited:
        if not valid_indices:
            return 1.0
        return 0.0 if require_citation_when_context else 1.0
    if not set(cited).issubset(valid_indices):
        return 0.0
    return 1.0


def latency_percentiles(latencies_ms: list[float]) -> tuple[float, float]:
    """Return (p50_ms, p95_ms) for a list of latency measurements."""
    if not latencies_ms:
        return 0.0, 0.0
    ordered = sorted(latencies_ms)
    n = len(ordered)
    p50 = ordered[int(0.50 * (n - 1))]
    p95 = ordered[int(0.95 * (n - 1))]
    return p50, p95


__all__ = [
    "citation_precision",
    "detect_abstention",
    "extract_citation_indices",
    "groundedness_score",
    "latency_percentiles",
    "mean_reciprocal_rank",
    "ndcg_at_k",
    "recall_at_k",
    "verify_citations",
]
