from pathlib import Path

from src.embeddings.hash_provider import HashEmbeddingProvider
from src.evaluation.harness import EvalCase, run_eval_suite
from src.index.corpus import ChunkIndex
from src.llm_client.fake import FakeLLMProvider
from src.retrieve.types import RetrievalConfig


def test_eval_suite_offline(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "algo.md").write_text(
        "# Fibonacci\n\nMemoization stores fibonacci subproblem results.\n\n"
        "# Sorting\n\nQuick sort partitions around a pivot.\n",
        encoding="utf-8",
    )
    provider = HashEmbeddingProvider(dim=64)
    index = ChunkIndex.from_directory(kb, embedding_provider=provider)
    fib_ids = tuple(c.chunk_id for c in index.chunks if "fibonacci" in c.text.lower())
    assert fib_ids

    cases = [
        EvalCase(
            case_id="fib",
            query="fibonacci memoization",
            question="How does memoization help Fibonacci?",
            relevant_chunk_ids=fib_ids,
            language="en",
        )
    ]
    report = run_eval_suite(
        index,
        cases,
        k=3,
        retrieval_config=RetrievalConfig(top_k=3, mode="hybrid", fusion_k=6),
        embedding_provider=provider,
        llm=FakeLLMProvider(),
    )
    assert report.mean_recall > 0
    assert report.mean_mrr > 0
    assert report.mean_groundedness == 1.0
    payload = report.to_dict()
    assert payload["k"] == 3
