"""Tests for nDCG, citation precision, latency percentiles, and benchmark dataset."""

from __future__ import annotations

from pathlib import Path

from src.embeddings.hash_provider import HashEmbeddingProvider
from src.evaluation.harness import load_eval_cases, run_eval
from src.evaluation.metrics import citation_precision, latency_percentiles, ndcg_at_k
from src.index.corpus import ChunkIndex
from src.retrieve.types import RetrievalConfig


def test_ndcg_citation_precision_and_percentiles() -> None:
    assert ndcg_at_k({"a"}, ["a", "b", "c"], 3) == 1.0
    assert 0.5 < ndcg_at_k({"a"}, ["b", "a", "c"], 3) < 0.7
    assert ndcg_at_k({"a"}, ["b", "c"], 2) == 0.0

    assert citation_precision("Fact [1] and [2].", valid_indices={1, 2}) == 1.0
    assert citation_precision("Fact [1] and [9].", valid_indices={1, 2}) == 0.5

    p50, p95 = latency_percentiles([1.0, 2.0, 3.0, 4.0, 5.0])
    assert p50 == 3.0
    assert p95 >= 4.0


def test_bundled_32_case_benchmark_runs_cleanly() -> None:
    cases = load_eval_cases(Path("eval/benchmark_dataset.json"))
    assert len(cases) >= 30
    prov = HashEmbeddingProvider(dim=64)
    idx = ChunkIndex.from_directory(Path("sample_corpus"), max_chunk_chars=1800, embedding_provider=prov)
    rep = run_eval(cases, idx, retrieval_config=RetrievalConfig(top_k=5, mode="hybrid"), embedding_provider=prov)
    assert rep.mean_recall_at_k > 0.8
    assert rep.mean_citation_precision == 1.0
    assert rep.abstention_accuracy == 1.0
