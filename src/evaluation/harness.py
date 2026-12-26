"""Lightweight RAG evaluation harness over fixture cases."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from src.augment.builder import build_augmented
from src.augment.types import AugmentOptions
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.embeddings.protocol import EmbeddingProvider
from src.evaluation.metrics import groundedness_score, mean_reciprocal_rank, recall_at_k
from src.index.corpus import ChunkIndex
from src.llm_client.fake import FakeLLMProvider
from src.llm_client.protocol import LLMProvider
from src.retrieve.pipeline import retrieve_from_index
from src.retrieve.types import RetrievalConfig


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    query: str
    question: str
    relevant_chunk_ids: tuple[str, ...]
    language: str = "en"


@dataclass
class CaseResult:
    case_id: str
    recall_at_k: float
    mrr: float
    groundedness: float
    retrieved_ids: list[str] = field(default_factory=list)
    answer: str = ""


@dataclass
class EvalReport:
    results: list[CaseResult]
    k: int

    @property
    def mean_recall(self) -> float:
        if not self.results:
            return 0.0
        return sum(r.recall_at_k for r in self.results) / len(self.results)

    @property
    def mean_mrr(self) -> float:
        if not self.results:
            return 0.0
        return sum(r.mrr for r in self.results) / len(self.results)

    @property
    def mean_groundedness(self) -> float:
        if not self.results:
            return 0.0
        return sum(r.groundedness for r in self.results) / len(self.results)

    def to_dict(self) -> dict[str, object]:
        return {
            "k": self.k,
            "mean_recall": self.mean_recall,
            "mean_mrr": self.mean_mrr,
            "mean_groundedness": self.mean_groundedness,
            "cases": [
                {
                    "case_id": r.case_id,
                    "recall_at_k": r.recall_at_k,
                    "mrr": r.mrr,
                    "groundedness": r.groundedness,
                    "retrieved_ids": r.retrieved_ids,
                    "answer": r.answer,
                }
                for r in self.results
            ],
        }


def load_eval_cases(path: Path) -> list[EvalCase]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    cases: list[EvalCase] = []
    for row in raw:
        cases.append(
            EvalCase(
                case_id=str(row["case_id"]),
                query=str(row["query"]),
                question=str(row.get("question") or row["query"]),
                relevant_chunk_ids=tuple(row["relevant_chunk_ids"]),
                language=str(row.get("language") or "en"),
            )
        )
    return cases


def run_eval_suite(
    index: ChunkIndex,
    cases: list[EvalCase],
    *,
    k: int = 5,
    retrieval_config: RetrievalConfig | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    llm: LLMProvider | None = None,
) -> EvalReport:
    """Run retrieval + generation eval with offline-friendly defaults."""
    config = retrieval_config or RetrievalConfig(top_k=k, mode="hybrid")
    provider = embedding_provider or HashEmbeddingProvider()
    generator = llm or FakeLLMProvider()
    results: list[CaseResult] = []

    for case in cases:
        hits = retrieve_from_index(
            case.query,
            index,
            config,
            embedding_provider=provider,
        )
        retrieved_ids = [h.chunk_id for h in hits]
        relevant = set(case.relevant_chunk_ids)
        messages, citations = build_augmented(
            hits,
            case.question,
            AugmentOptions(language=case.language),
        )
        answer = generator.generate(messages)
        valid = {c.index for c in citations}
        results.append(
            CaseResult(
                case_id=case.case_id,
                recall_at_k=recall_at_k(relevant, retrieved_ids, k),
                mrr=mean_reciprocal_rank(relevant, retrieved_ids),
                groundedness=groundedness_score(answer, valid_indices=valid),
                retrieved_ids=retrieved_ids,
                answer=answer,
            )
        )
    return EvalReport(results=results, k=k)
