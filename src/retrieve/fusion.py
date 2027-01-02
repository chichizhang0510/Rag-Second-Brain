"""Reciprocal Rank Fusion (RRF) over ranked hit lists."""

from __future__ import annotations

from src.retrieve.types import RetrievalHit


def reciprocal_rank_fusion(
    ranked_lists: list[list[RetrievalHit]],
    *,
    rrf_k: int = 60,
    top_k: int = 5,
) -> list[RetrievalHit]:
    """Fuse multiple ranked lists with classic RRF.

    score(d) = sum_i 1 / (rrf_k + rank_i(d))
    where rank is 1-based within each list.
    """
    if top_k <= 0:
        return []
    if rrf_k < 0:
        raise ValueError("rrf_k must be >= 0")

    scores: dict[str, float] = {}
    best: dict[str, RetrievalHit] = {}
    channels_map: dict[str, list[str]] = {}

    for hits in ranked_lists:
        for rank, hit in enumerate(hits, start=1):
            scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (rrf_k + rank)
            ch_list = channels_map.setdefault(hit.chunk_id, [])
            for ch in hit.channels:
                if ch not in ch_list:
                    ch_list.append(ch)
            prev = best.get(hit.chunk_id)
            if prev is None or hit.score > prev.score:
                best[hit.chunk_id] = hit

    ordered = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    out: list[RetrievalHit] = []
    for chunk_id, fused in ordered[:top_k]:
        hit = best[chunk_id]
        out.append(
            RetrievalHit(
                chunk_id=hit.chunk_id,
                source=hit.source,
                heading=hit.heading,
                heading_path=hit.heading_path,
                text=hit.text,
                score=float(fused),
                start_line=hit.start_line,
                end_line=hit.end_line,
                channels=tuple(channels_map[chunk_id]),
                file_type=hit.file_type,
                tags=hit.tags,
                page=hit.page,
                rel_path=hit.rel_path,
            )
        )
    return out
