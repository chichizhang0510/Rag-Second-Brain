from src.retrieve.fusion import reciprocal_rank_fusion
from src.retrieve.types import RetrievalHit


def _hit(cid: str, score: float) -> RetrievalHit:
    return RetrievalHit(cid, "s.md", "h", "s.md > h", "t", score, channels=("x",))


def test_rrf_prefers_consensus() -> None:
    a = [_hit("a", 10), _hit("b", 9), _hit("c", 8)]
    b = [_hit("b", 5), _hit("a", 4), _hit("d", 3)]
    fused = reciprocal_rank_fusion([a, b], rrf_k=60, top_k=3)
    assert fused[0].chunk_id in {"a", "b"}
    assert {h.chunk_id for h in fused} <= {"a", "b", "c", "d"}


def test_rrf_empty_and_topk_zero() -> None:
    assert reciprocal_rank_fusion([], top_k=5) == []
    assert reciprocal_rank_fusion([[_hit("a", 1)]], top_k=0) == []
