"""Tests for alias-free multilingual constraint verification and cross-lingual extractive framing."""

from __future__ import annotations

import src.generation.constraints as constraints_mod
from src.contracts import QueryPlan
from src.generation.config import GenerationConfig
from src.generation.constraints import ConstraintConflictChecker
from src.generation.crag import CRAGDecision
from src.generation.extractive import EnhancedExtractiveGenerator
from src.generation.protocols import EvidencePassage, LexicalFallbackReranker, normalize_candidate


class _StubMultilingualEmbedder:
    """Deterministic stub mapping semantically equivalent EN/ZH concepts to identical vectors."""

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            low = t.lower()
            if "一致" in low or "consistent hashing" in low:
                out.append([1.0, 0.0, 0.0])
            elif "虚拟节点" in low or "virtual node" in low:
                out.append([0.0, 1.0, 0.0])
            else:
                out.append([0.0, 0.0, 1.0])
        return out


def test_no_hardcoded_bilingual_alias_table() -> None:
    assert not hasattr(constraints_mod, "_BILINGUAL_ALIASES")


def test_multilingual_embedding_verifies_cross_lingual_entity_without_aliases() -> None:
    checker = ConstraintConflictChecker()
    plan = QueryPlan(
        original_query="一致性哈希中的虚拟节点有什么作用？",
        resolved_query="一致性哈希中的虚拟节点有什么作用？",
        sub_queries=("一致性哈希中的虚拟节点有什么作用？",),
        is_followup=False,
        detected_lang="zh",
        constraints=("一致性哈希", "虚拟节点"),
    )
    passages = [
        normalize_candidate(
            EvidencePassage(
                chunk_id="ch-1",
                heading_path="Distributed Systems > Consistent Hashing",
                text="Consistent hashing uses virtual nodes to balance load across the hash ring.",
                rerank_score=0.85,
            ),
            0,
        )
    ]
    res = checker.check(plan, passages, embedding_provider=_StubMultilingualEmbedder())
    assert res.has_hard_conflict is False
    assert not res.conflicts


def test_extractive_cross_lingual_frames_in_question_language() -> None:
    gen = EnhancedExtractiveGenerator(GenerationConfig())
    en_passage = normalize_candidate(
        EvidencePassage(
            chunk_id="http-1",
            heading_path="Networking > HTTP/3",
            text="HTTP/3 runs over QUIC and eliminates TCP head-of-line blocking.",
            rerank_score=0.92,
        ),
        0,
    )
    zh_plan = QueryPlan(
        original_query="HTTP/3 相比 HTTP/2 有什么优势？",
        resolved_query="HTTP/3 相比 HTTP/2 有什么优势？",
        sub_queries=("HTTP/3 相比 HTTP/2 有什么优势？",),
        is_followup=False,
        detected_lang="zh",
        constraints=(),
    )
    crag = CRAGDecision(
        route="correct",
        top_score=0.92,
        selected_passages=(en_passage,),
        selected_scores=(0.92,),
        sub_query_coverage={zh_plan.resolved_query: True},
        sub_query_best_passages={zh_plan.resolved_query: (1,)},
        uncovered_sub_queries=(),
    )
    ans = gen.generate_draft(zh_plan, crag, LexicalFallbackReranker(), embedding_provider=_StubMultilingualEmbedder())
    assert ans.startswith("根据英文笔记中的相关内容：")
    assert "[1]" in ans
