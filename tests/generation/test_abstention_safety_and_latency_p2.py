"""Unit tests for abstention safety guardrails, citation splitting, and attribution fast path."""

from __future__ import annotations

from collections.abc import Sequence

from src.generation.attribution import SentenceAttributionGuard
from src.generation.config import GenerationConfig
from src.generation.constraints import ConstraintConflictChecker
from src.generation.crag import CRAGDecision
from src.generation.protocols import EvidencePassage, NormalizedPassage, normalize_candidate
from src.generation.text_utils import clean_latex_and_code, split_sentences
from src.query.constraints import extract_constraints
from src.query.planner import QueryPlanner


class _CountingReranker:
    def __init__(self, fixed_score: float = 0.9) -> None:
        self.calls = 0
        self.fixed_score = fixed_score

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        self.calls += 1
        return [self.fixed_score for _ in passages]


def _make_passage(text: str, *, chunk_id: str = "d1-c1", source: str = "notes.md") -> NormalizedPassage:
    return normalize_candidate(
        EvidencePassage(
            chunk_id=chunk_id,
            text=text,
            score=0.8,
            source=source,
        )
    )


def test_split_sentences_preserves_trailing_citations_for_zh_and_en() -> None:
    zh = "在自回归解码阶段，KV-Cache 缓存历史层的 Key 和 Value 张量。[1]内存占用随上下文长度线性增长。[2]"
    zh_sents = split_sentences(zh)
    assert len(zh_sents) == 2
    assert zh_sents[0].endswith("[1]")
    assert zh_sents[1].endswith("[2]")

    en = "TLS 1.3 reduces handshake latency to 1-RTT. [1] It also removes static RSA key exchange. [2]"
    en_sents = split_sentences(en)
    assert len(en_sents) == 2
    assert "[1]" in en_sents[0]
    assert "[2]" in en_sents[1]


def test_clean_latex_strips_invisible_math_format_chars() -> None:
    raw = "Merge sort runs in O(n\u2061log\u2061n) time\u200b."
    cleaned = clean_latex_and_code(raw)
    assert "\u2061" not in cleaned
    assert "\u200b" not in cleaned
    assert "O(nlogn)" in cleaned


def test_extract_query_constraints_captures_snake_case_identifiers() -> None:
    constraints = extract_constraints(
        "What statement_timeout value is required for max_connections on read replicas?"
    )
    assert "statement_timeout" in constraints
    assert "max_connections" in constraints


def test_constraint_checker_blocks_missing_comparison_entity_and_missing_duration() -> None:
    planner = QueryPlanner()
    checker = ConstraintConflictChecker()

    # Missing distinct entity in comparison must remain a hard conflict (not downgraded to soft_notes)
    plan_entity = planner.plan("How does gRPC streaming compare to WebSocket in our architecture notes?")
    grpc_ev = [_make_passage("gRPC uses HTTP/2 multiplexing and Protocol Buffers for low-latency streaming.")]
    res_entity = checker.check(plan_entity, grpc_ev)
    assert res_entity.has_hard_conflict
    assert not res_entity.soft_notes

    # Missing explicit duration when evidence has no duration in that unit must fail
    plan_dur = planner.plan("What is the 90-day archive retention policy for audit logs?")
    audit_ev = [_make_passage("Audit logs record authentication events and permission changes in JSON format.")]
    res_dur = checker.check(plan_dur, audit_ev)
    assert res_dur.has_hard_conflict
    assert any(c.kind == "numeric_mismatch" for c in res_dur.conflicts)


def test_constraint_checker_allows_soft_version_baseline_comparison() -> None:
    planner = QueryPlanner()
    checker = ConstraintConflictChecker()
    plan = planner.plan("How does TLS 1.3 compare to TLS 1.2?")
    tls_ev = [_make_passage("TLS 1.3 uses a 1-RTT handshake and removes RSA key exchange.")]
    res = checker.check(plan, tls_ev)
    assert not res.has_hard_conflict
    assert len(res.soft_notes) >= 1


def test_attribution_guard_fast_verbatim_containment_skips_reranker_for_uncited_fragment() -> None:
    reranker = _CountingReranker()
    guard = SentenceAttributionGuard(GenerationConfig())
    passage_text = (
        "B+ trees store all values in leaf nodes linked sequentially for fast range scans. "
        "LSM trees buffer writes in a memtable before flushing SSTables to disk."
    )
    passages = [_make_passage(passage_text, source="db.md")]
    decision = CRAGDecision(
        route="correct",
        top_score=0.85,
        selected_passages=tuple(passages),
        selected_scores=(0.85,),
        sub_query_coverage={},
        sub_query_best_passages={},
        uncovered_sub_queries=(),
    )
    answer = "B+ trees store all values in leaf nodes linked sequentially for fast range scans."
    result = guard.verify(answer, decision, reranker, mode_used="extractive")
    assert not result.abstained
    assert len(result.sentence_attribution) == 1
    assert reranker.calls == 0
