"""Protocols and candidate normalization for Track E grounded generation."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from src.retrieve.tokenize import tokenize


@runtime_checkable
class RerankerProtocol(Protocol):
    """Minimal reranker interface exposed by Track B (cross-encoder / ONNX reranker)."""

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        """Return relevance scores in [0.0, 1.0] aligned with passages."""


@runtime_checkable
class RetrievedCandidate(Protocol):
    """Structural protocol accepted by AnswerGenerator.generate().

    Compatible with Track B's RetrievedCandidate, RetrievalHit, ChunkRecord,
    and EvidencePassage.
    """

    @property
    def chunk_id(self) -> str: ...

    @property
    def text(self) -> str: ...

    @property
    def score(self) -> float: ...


@dataclass(frozen=True, slots=True)
class EvidencePassage:
    """Concrete RetrievedCandidate implementation for callers and unit tests."""

    chunk_id: str
    text: str
    score: float = 0.0
    parent_id: str = ""
    parent_text: str = ""
    rel_path: str = ""
    heading_path: str = ""
    rerank_score: float | None = None
    page_number: int | None = None
    start_line: int = 0
    end_line: int = 0
    source: str = ""
    dense_score: float = 0.0
    bm25_score: float = 0.0
    rrf_score: float = 0.0
    channels: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class NormalizedPassage:
    """Uniform internal view over any RetrievedCandidate-compatible object."""

    chunk_id: str
    parent_id: str
    rel_path: str
    heading_path: str
    text: str
    parent_text: str
    initial_score: float
    rerank_score: float | None
    page_number: int | None
    start_line: int
    end_line: int
    dense_score: float = 0.0
    bm25_score: float = 0.0
    rrf_score: float = 0.0
    channels: tuple[str, ...] = ()

    @property
    def generation_text(self) -> str:
        """Prefer full parent context when present, falling back to child text."""
        return self.parent_text.strip() or self.text.strip()

    @property
    def scoring_text(self) -> str:
        """Text representation used for reranking and attribution scoring."""
        body = self.generation_text[:1800]
        if self.heading_path:
            return f"{self.heading_path}\n{body}"
        return body


def normalize_candidate(candidate: Any, index: int = 0) -> NormalizedPassage:
    """Convert any RetrievedCandidate, RetrievalHit, ChunkRecord, or dict into NormalizedPassage."""
    if isinstance(candidate, dict):
        get = candidate.get
    else:
        def get(key: str, default: Any = None) -> Any:
            return getattr(candidate, key, default)

    chunk_id = str(get("chunk_id") or f"cand-{index}")
    parent_id = str(get("parent_id") or chunk_id)
    rel_path = str(get("rel_path") or get("source") or "")
    heading_path = str(get("heading_path") or get("heading") or rel_path)
    text = str(get("text") or "")
    parent_text = str(get("parent_text") or "") or text
    raw_score = get("score", 0.0)
    initial_score = float(raw_score) if raw_score is not None else 0.0
    raw_rerank = get("rerank_score", None)
    rerank_score = float(raw_rerank) if raw_rerank is not None else None
    page_raw = get("page_number", None)
    if page_raw is None:
        page_raw = get("page", None)
    page_number = int(page_raw) if page_raw is not None else None
    start_line = int(get("start_line") or 0)
    end_line = int(get("end_line") or 0)
    raw_dense = get("dense_score", 0.0)
    dense_score = float(raw_dense) if raw_dense is not None else 0.0
    raw_bm25 = get("bm25_score", 0.0)
    bm25_score = float(raw_bm25) if raw_bm25 is not None else 0.0
    raw_rrf = get("rrf_score", 0.0)
    rrf_score = float(raw_rrf) if raw_rrf is not None else 0.0
    raw_channels = get("channels", ())
    channels = tuple(str(c) for c in raw_channels) if raw_channels else ()

    return NormalizedPassage(
        chunk_id=chunk_id,
        parent_id=parent_id,
        rel_path=rel_path,
        heading_path=heading_path,
        text=text,
        parent_text=parent_text,
        initial_score=initial_score,
        rerank_score=rerank_score,
        page_number=page_number,
        start_line=start_line,
        end_line=end_line,
        dense_score=dense_score,
        bm25_score=bm25_score,
        rrf_score=rrf_score,
        channels=channels,
    )


class ScorePairsRerankerAdapter:
    """Adapts legacy CrossEncoderReranker.score_pairs(query, texts) to RerankerProtocol."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if not passages:
            return []
        raw = self._inner.score_pairs(query, list(passages))
        return [max(0.0, min(1.0, float(s))) for s in raw]


_EN_STOP = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "to", "of", "in", "on", "at", "for", "with", "by", "from", "as",
    "and", "or", "not", "this", "that", "it", "its", "what", "how", "why",
    "when", "where", "which", "who", "does", "do", "did", "can", "could",
    "should", "would", "about", "into", "between", "under", "over", "use",
    "using", "used", "have", "has", "had", "more", "most", "some", "any",
    "than", "then", "also", "such", "make", "need", "there", "their", "they",
    "you", "your", "our", "we", "explain", "describe", "tell", "give",
    "compare", "difference",
})
_ZH_STOP = frozenset({
    "的", "了", "是", "在", "有", "和", "与", "为", "中", "到", "对", "从", "以",
    "及", "或", "也", "都", "就", "而", "被", "把", "让", "给", "等", "个", "这",
    "那", "哪", "几", "什", "么", "怎", "吗", "呢", "吧", "啊", "可", "能", "会",
    "要", "不", "没", "很", "更", "最", "什么", "为什么", "怎么", "如何", "哪些", "多少",
})
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def _stem_en(word: str) -> str:
    if len(word) <= 4 or not word.isascii():
        return word
    for suffix in ("ing", "ied", "ies", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            base = word[: -len(suffix)]
            if suffix == "ies":
                return base + "y"
            if len(base) >= 2 and base[-1] == base[-2] and suffix in {"ed", "ing"}:
                return base[:-1]
            return base
    return word


def _content_terms(text: str) -> set[str]:
    terms: set[str] = set()
    for tok in tokenize(text):
        low = tok.lower()
        if low in _EN_STOP or low in _ZH_STOP:
            continue
        if len(low) == 1 and not ("\u4e00" <= low <= "\u9fff"):
            continue
        terms.add(_stem_en(low))
    for seg in _CJK_RE.findall(text):
        if len(seg) >= 2:
            for i in range(len(seg) - 1):
                bg = seg[i : i + 2]
                if bg not in _ZH_STOP:
                    terms.add(bg)
    return terms


class LexicalFallbackReranker:
    """Zero-dependency bilingual lexical scorer used when no neural reranker is provided."""

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if not passages:
            return []
        q_terms = _content_terms(query)
        q_low = query.lower().strip()
        if not q_terms:
            return [0.0 for _ in passages]

        scores: list[float] = []
        for passage in passages:
            p_terms = _content_terms(passage)
            if not p_terms:
                scores.append(0.0)
                continue
            overlap = len(q_terms & p_terms)
            recall = overlap / len(q_terms)
            # Precision-weighted bonus for tight focused passages
            precision = overlap / max(1, min(len(p_terms), 40))
            phrase_bonus = 0.12 if (len(q_low) >= 6 and q_low in passage.lower()) else 0.0
            raw = 0.72 * recall + 0.28 * precision + phrase_bonus
            scores.append(max(0.0, min(1.0, raw)))
        return scores


def resolve_reranker(reranker: Any | None) -> RerankerProtocol:
    """Resolve any RerankerProtocol, legacy CrossEncoderReranker, or None."""
    if reranker is None:
        return LexicalFallbackReranker()
    if isinstance(reranker, RerankerProtocol):
        return reranker
    if hasattr(reranker, "score_pairs") and callable(reranker.score_pairs):
        return ScorePairsRerankerAdapter(reranker)
    raise TypeError(
        f"Reranker must implement score(query, passages) or score_pairs(query, texts); got {type(reranker).__name__}"
    )


def fast_semantic_scores(
    query: str,
    passages: Sequence[str],
    embedding_provider: Any | None = None,
) -> list[float] | None:
    """Fast (~15-25ms) BGE-M3 dense cosine + lexical overlap scorer for span/attribution tiers.

    Returns None when no neural embedding_provider is supplied (or if it is HashEmbeddingProvider).
    """
    if embedding_provider is None or not passages:
        return None
    from src.embeddings.hash_provider import HashEmbeddingProvider

    if isinstance(embedding_provider, HashEmbeddingProvider):
        return None
    lex_scores = LexicalFallbackReranker().score(query, passages)
    texts = [query] + [p[:600] for p in passages]
    if hasattr(embedding_provider, "embed_queries") and hasattr(embedding_provider, "embed_documents"):
        q_vec = embedding_provider.embed_queries([query])[0]
        p_vecs = embedding_provider.embed_documents([p[:600] for p in passages])
    else:
        vecs = embedding_provider.embed(texts)
        q_vec = vecs[0]
        p_vecs = vecs[1:]
    sims = p_vecs @ q_vec
    out: list[float] = []
    for sim, lex in zip(sims, lex_scores, strict=True):
        # Rescale cosine [0.25..0.85] -> [0..1] and blend with lexical overlap
        cos_norm = max(0.0, min(1.0, (float(sim) - 0.25) / 0.60))
        out.append(max(0.0, min(1.0, 0.68 * cos_norm + 0.32 * float(lex))))
    return out
