"""Unit tests for multi-signal CRAG calibration, comparison constraints, and follow-up coreference."""

from __future__ import annotations

from src.contracts import QueryPlan
from src.generation.config import GenerationConfig
from src.generation.constraints import ConstraintConflictChecker
from src.generation.crag import CRAGRouter
from src.generation.protocols import EvidencePassage, normalize_candidate
from src.generation.text_utils import extract_clean_sentences
from src.pipeline import _query_focused_snippet
from src.query.planner import QueryPlanner
from src.query.types import QueryPlannerConfig


class _FixedReranker:
    def __init__(self, scores: list[float]) -> None:
        self._scores = scores

    def score(self, query: str, passages: object) -> list[float]:
        return list(self._scores)


def test_crag_multi_signal_accepts_strong_dense_with_clear_margin() -> None:
    cfg = GenerationConfig()
    router = CRAGRouter(cfg)
    plan = QueryPlan(
        original_query="How does Raft random election timeout prevent split votes?",
        resolved_query="How does Raft random election timeout prevent split votes?",
        sub_queries=("How does Raft random election timeout prevent split votes?",),
        is_followup=False,
        detected_lang="en",
        constraints=(),
    )
    passages = [
        normalize_candidate(
            EvidencePassage(
                chunk_id="c1",
                text="Raft uses randomized election timeouts to avoid split votes.",
                rerank_score=0.045,
                dense_score=0.63,
                channels=("dense", "bm25"),
            ),
            0,
        ),
        normalize_candidate(
            EvidencePassage(chunk_id="c2", text="Unrelated 1", rerank_score=0.0002, dense_score=0.35),
            1,
        ),
        normalize_candidate(
            EvidencePassage(chunk_id="c3", text="Unrelated 2", rerank_score=0.0001, dense_score=0.31),
            2,
        ),
    ]
    decision = router.route(plan, passages, _FixedReranker([0.045, 0.0002, 0.0001]))
    assert decision.route == "ambiguous"
    assert len(decision.selected_passages) >= 1


def test_crag_multi_signal_still_abstains_on_out_of_corpus_noise() -> None:
    cfg = GenerationConfig()
    router = CRAGRouter(cfg)
    plan = QueryPlan(
        original_query="What is the capital of Mars?",
        resolved_query="What is the capital of Mars?",
        sub_queries=("What is the capital of Mars?",),
        is_followup=False,
        detected_lang="en",
        constraints=(),
    )
    passages = [
        normalize_candidate(
            EvidencePassage(chunk_id="c1", text="Unrelated", rerank_score=0.003, dense_score=0.36, channels=("dense",)),
            0,
        ),
        normalize_candidate(
            EvidencePassage(chunk_id="c2", text="Unrelated", rerank_score=0.001, dense_score=0.32, channels=("dense",)),
            1,
        ),
    ]
    decision = router.route(plan, passages, _FixedReranker([0.003, 0.001]))
    assert decision.route == "incorrect"


def test_comparison_constraint_emits_soft_note_instead_of_hard_conflict() -> None:
    checker = ConstraintConflictChecker()
    plan = QueryPlan(
        original_query="Compare TLS 1.3 vs TLS 1.2",
        resolved_query="Compare TLS 1.3 vs TLS 1.2",
        sub_queries=("Compare TLS 1.3 vs TLS 1.2",),
        is_followup=False,
        detected_lang="en",
        constraints=("TLS 1.3", "TLS 1.2"),
    )
    passages = [
        normalize_candidate(
            EvidencePassage(
                chunk_id="tls",
                text="TLS 1.3 cuts handshake latency to a single round-trip (1-RTT).",
                rerank_score=0.8,
            ),
            0,
        )
    ]
    res = checker.check(plan, passages)
    assert res.has_hard_conflict is False
    assert len(res.soft_notes) == 1
    assert "TLS 1.2" in res.soft_notes[0]


def test_single_value_numeric_mismatch_remains_hard_conflict() -> None:
    checker = ConstraintConflictChecker()
    plan = QueryPlan(
        original_query="What is the 14-day retention policy?",
        resolved_query="What is the 14-day retention policy?",
        sub_queries=("What is the 14-day retention policy?",),
        is_followup=False,
        detected_lang="en",
        constraints=("14-day",),
    )
    passages = [
        normalize_candidate(
            EvidencePassage(chunk_id="p1", text="Logs are retained for 7 days.", rerank_score=0.7),
            0,
        )
    ]
    res = checker.check(plan, passages)
    assert res.has_hard_conflict is True


def test_chinese_implicit_followup_resolves_with_history() -> None:
    planner = QueryPlanner(QueryPlannerConfig(backend="rule"))
    plan = planner.plan(
        "负权边会怎样？",
        history=[("Dijkstra算法是如何工作的？", "Dijkstra uses a priority queue.")],
    )
    assert plan.is_followup is True
    assert "Dijkstra" in plan.resolved_query
    assert "负权边" in plan.resolved_query


def test_extract_clean_sentences_preserves_valid_chinese_starters() -> None:
    text = "在自回归解码阶段，KV-Cache 缓存历史层的 Key 和 Value 张量。内存占用随上下文长度线性增长。"
    sents = extract_clean_sentences(text)
    assert len(sents) == 2
    assert sents[0].startswith("在自回归解码阶段")


def test_query_focused_snippet_anchors_on_matched_child() -> None:
    parent = ("Intro filler. " * 120) + "TARGET_CHILD_FACT: lock_timeout is 2 seconds." + (" Tail filler." * 80)
    child = "TARGET_CHILD_FACT: lock_timeout is 2 seconds."
    snippet = _query_focused_snippet("unrelated cross-lingual query", "Doc > Sec", parent, child_text=child, max_chars=400)
    assert "TARGET_CHILD_FACT" in snippet
