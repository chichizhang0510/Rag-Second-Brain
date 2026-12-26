from src.augment.builder import build_augmented, build_citations
from src.retrieve.types import RetrievalHit


def test_build_citations_and_augmented_messages() -> None:
    hits = [
        RetrievalHit("A:1", "A.md", "H1", "A.md > H1", "alpha", 2.0, start_line=1, end_line=3),
        RetrievalHit("B:1", "B.md", "H2", "B.md > H2", "beta", 1.5, start_line=4, end_line=5),
    ]
    cites = build_citations(hits)
    assert [c.index for c in cites] == [1, 2]
    assert cites[0].chunk_id == "A:1"
    messages, cites2 = build_augmented(hits, "What is alpha?")
    assert cites2 == cites
    assert "id=A:1" in messages[1]["content"]
    assert "[1]" in messages[0]["content"] or "cite" in messages[0]["content"].lower() or "[" in messages[0]["content"]
