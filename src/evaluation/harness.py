"""End-to-end RAG evaluation harness (Recall@k, MRR, nDCG, citations, abstention, latency)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from src.augment.builder import build_augmented
from src.augment.citations import detect_abstention
from src.augment.types import AugmentOptions
from src.embeddings.protocol import EmbeddingProvider
from src.evaluation.metrics import (
    citation_precision,
    groundedness_score,
    latency_percentiles,
    mean_reciprocal_rank,
    ndcg_at_k,
    recall_at_k,
)
from src.index.corpus import ChunkIndex
from src.llm_client.local_extractive import LocalExtractiveLLM
from src.llm_client.protocol import LLMProvider
from src.retrieve.pipeline import retrieve_from_index
from src.retrieve.rerank import Reranker
from src.retrieve.types import RetrievalConfig, RetrievalFilter


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    query: str
    question: str
    relevant_chunk_ids: tuple[str, ...] = ()
    relevant_sources: tuple[str, ...] = ()
    relevant_heading_substrings: tuple[str, ...] = ()
    expected_keywords: tuple[str, ...] = ()
    unanswerable: bool = False
    language: str = "en"
    category: str = "general"
    filter_file_types: tuple[str, ...] = ()
    filter_tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    category: str
    unanswerable: bool
    recall_at_1: float
    recall_at_3: float
    recall_at_k: float
    mrr: float
    ndcg_at_k: float
    groundedness: float
    citation_precision: float
    abstained: bool
    abstention_correct: bool
    latency_ms: float
    retrieved_ids: list[str]
    answer: str


@dataclass(frozen=True)
class EvalReport:
    results: list[CaseResult]
    k: int
    label: str = "default"
    index_ms: float = 0.0
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def answerable_results(self) -> list[CaseResult]:
        return [r for r in self.results if not r.unanswerable]

    @property
    def unanswerable_results(self) -> list[CaseResult]:
        return [r for r in self.results if r.unanswerable]

    @property
    def mean_recall_at_1(self) -> float:
        rs = self.answerable_results
        return sum(r.recall_at_1 for r in rs) / len(rs) if rs else 0.0

    @property
    def mean_recall_at_3(self) -> float:
        rs = self.answerable_results
        return sum(r.recall_at_3 for r in rs) / len(rs) if rs else 0.0

    @property
    def mean_recall(self) -> float:
        return self.mean_recall_at_k

    @property
    def mean_recall_at_k(self) -> float:
        rs = self.answerable_results
        return sum(r.recall_at_k for r in rs) / len(rs) if rs else 0.0

    @property
    def mean_mrr(self) -> float:
        rs = self.answerable_results
        return sum(r.mrr for r in rs) / len(rs) if rs else 0.0

    @property
    def mean_ndcg_at_k(self) -> float:
        rs = self.answerable_results
        return sum(r.ndcg_at_k for r in rs) / len(rs) if rs else 0.0

    @property
    def mean_groundedness(self) -> float:
        return sum(r.groundedness for r in self.results) / len(self.results) if self.results else 0.0

    @property
    def mean_citation_precision(self) -> float:
        return sum(r.citation_precision for r in self.results) / len(self.results) if self.results else 0.0

    @property
    def abstention_accuracy(self) -> float:
        rs = self.unanswerable_results
        return sum(1.0 for r in rs if r.abstention_correct) / len(rs) if rs else 1.0

    @property
    def latency_p50_ms(self) -> float:
        return latency_percentiles([r.latency_ms for r in self.results])[0]

    @property
    def latency_p95_ms(self) -> float:
        return latency_percentiles([r.latency_ms for r in self.results])[1]

    def to_dict(self) -> dict[str, object]:
        return {
            "label": self.label,
            "k": self.k,
            "cases": len(self.results),
            "mean_recall_at_1": round(self.mean_recall_at_1, 4),
            "mean_recall_at_3": round(self.mean_recall_at_3, 4),
            "mean_recall": round(self.mean_recall_at_k, 4),
            "mean_mrr": round(self.mean_mrr, 4),
            "mean_ndcg_at_k": round(self.mean_ndcg_at_k, 4),
            "mean_groundedness": round(self.mean_groundedness, 4),
            "mean_citation_precision": round(self.mean_citation_precision, 4),
            "abstention_accuracy": round(self.abstention_accuracy, 4),
            "index_ms": round(self.index_ms, 2),
            "latency_p50_ms": round(self.latency_p50_ms, 2),
            "latency_p95_ms": round(self.latency_p95_ms, 2),
        }


def load_eval_cases(path: Path) -> list[EvalCase]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    cases: list[EvalCase] = []
    for item in raw:
        cases.append(
            EvalCase(
                case_id=item["case_id"],
                query=item["query"],
                question=item.get("question", item["query"]),
                relevant_chunk_ids=tuple(item.get("relevant_chunk_ids", [])),
                relevant_sources=tuple(item.get("relevant_sources", [])),
                relevant_heading_substrings=tuple(item.get("relevant_heading_substrings", [])),
                expected_keywords=tuple(item.get("expected_keywords", [])),
                unanswerable=bool(item.get("unanswerable", False)),
                language=item.get("language", "en"),
                category=item.get("category", "general"),
                filter_file_types=tuple(item.get("filter_file_types", [])),
                filter_tags=tuple(item.get("filter_tags", [])),
            )
        )
    return cases


def resolve_relevant_chunk_ids(case: EvalCase, index: ChunkIndex) -> set[str]:
    """Resolve gold chunk IDs directly or by (source, heading_substring) match."""
    if case.relevant_chunk_ids:
        return set(case.relevant_chunk_ids)
    if case.unanswerable:
        return set()
    matched: set[str] = set()
    sources = {s.lower() for s in case.relevant_sources}
    headings = [h.lower() for h in case.relevant_heading_substrings]
    for c in index.chunks:
        if sources and c.source.lower() not in sources:
            continue
        if headings:
            hp = f"{c.heading} {c.heading_path}".lower()
            if not any(h in hp for h in headings):
                continue
        if sources or headings:
            matched.add(c.chunk_id)
    return matched


def run_eval(
    cases: list[EvalCase],
    index: ChunkIndex,
    *,
    retrieval_config: RetrievalConfig | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    reranker: Reranker | None = None,
    llm: LLMProvider | None = None,
    label: str = "default",
    index_ms: float = 0.0,
) -> EvalReport:
    """Evaluate retrieval + grounded generation over a list of EvalCases."""
    cfg = retrieval_config or RetrievalConfig(top_k=5)
    k = cfg.top_k
    active_llm: LLMProvider = llm or LocalExtractiveLLM(embedding_provider=embedding_provider)
    results: list[CaseResult] = []

    for case in cases:
        t0 = time.perf_counter()
        case_filter = None
        if case.filter_file_types or case.filter_tags:
            case_filter = RetrievalFilter(
                file_types=case.filter_file_types,
                tags=case.filter_tags,
            )
        case_cfg = RetrievalConfig(
            top_k=cfg.top_k,
            min_score=cfg.min_score,
            include_heading_in_index_text=cfg.include_heading_in_index_text,
            max_chunk_chars=cfg.max_chunk_chars,
            mode=cfg.mode,
            fusion_k=cfg.fusion_k,
            rrf_k=cfg.rrf_k,
            enable_rerank=cfg.enable_rerank,
            rerank_backend=cfg.rerank_backend,
            rerank_model=cfg.rerank_model,
            filter=case_filter or cfg.filter,
        )

        hits = retrieve_from_index(
            case.query,
            index,
            case_cfg,
            embedding_provider=embedding_provider,
            reranker=reranker,
        )
        retrieved_ids = [h.chunk_id for h in hits]
        messages, citations = build_augmented(
            hits,
            case.question,
            AugmentOptions(language=case.language),
        )
        answer = active_llm.generate(messages)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        valid = {c.index for c in citations}
        relevant = resolve_relevant_chunk_ids(case, index)
        abstained = detect_abstention(answer)
        abstention_ok = abstained if case.unanswerable else (not abstained)

        results.append(
            CaseResult(
                case_id=case.case_id,
                category=case.category,
                unanswerable=case.unanswerable,
                recall_at_1=recall_at_k(relevant, retrieved_ids, 1),
                recall_at_3=recall_at_k(relevant, retrieved_ids, 3),
                recall_at_k=recall_at_k(relevant, retrieved_ids, k),
                mrr=mean_reciprocal_rank(relevant, retrieved_ids),
                ndcg_at_k=ndcg_at_k(relevant, retrieved_ids, k),
                groundedness=groundedness_score(answer, valid_indices=valid) if not abstained else 1.0,
                citation_precision=citation_precision(answer, valid_indices=valid),
                abstained=abstained,
                abstention_correct=abstention_ok,
                latency_ms=elapsed_ms,
                retrieved_ids=retrieved_ids,
                answer=answer,
            )
        )
    return EvalReport(results=results, k=k, label=label, index_ms=index_ms)


def run_eval_suite(
    index: ChunkIndex,
    cases: list[EvalCase],
    *,
    k: int = 5,
    retrieval_config: RetrievalConfig | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    llm: LLMProvider | None = None,
) -> EvalReport:
    """Backward-compatible wrapper around run_eval with offline defaults."""
    from src.embeddings.hash_provider import HashEmbeddingProvider
    from src.llm_client.fake import FakeLLMProvider

    cfg = retrieval_config or RetrievalConfig(top_k=k, mode="hybrid")
    return run_eval(
        cases,
        index,
        retrieval_config=cfg,
        embedding_provider=embedding_provider or HashEmbeddingProvider(),
        llm=llm or FakeLLMProvider(),
    )
