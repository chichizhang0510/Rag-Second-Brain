from src.evaluation.metrics import (
    extract_citation_indices,
    groundedness_score,
    mean_reciprocal_rank,
    recall_at_k,
)


def test_recall_and_mrr() -> None:
    relevant = {"a", "b"}
    retrieved = ["c", "a", "b"]
    assert recall_at_k(relevant, retrieved, k=2) == 0.5
    assert mean_reciprocal_rank(relevant, retrieved) == 0.5


def test_groundedness() -> None:
    assert groundedness_score("see [1] and [2]", valid_indices={1, 2}) == 1.0
    assert groundedness_score("see [9]", valid_indices={1, 2}) == 0.0
    assert groundedness_score("no cites", valid_indices={1}) == 0.0
    assert groundedness_score("no cites", valid_indices=set()) == 1.0
    assert extract_citation_indices("a [2] b [1]") == [2, 1]
