"""RAG evaluation: retrieval metrics and groundedness checks."""

from src.evaluation.harness import EvalCase, EvalReport, run_eval_suite
from src.evaluation.metrics import groundedness_score, mean_reciprocal_rank, recall_at_k

__all__ = [
    "EvalCase",
    "EvalReport",
    "run_eval_suite",
    "recall_at_k",
    "mean_reciprocal_rank",
    "groundedness_score",
]
