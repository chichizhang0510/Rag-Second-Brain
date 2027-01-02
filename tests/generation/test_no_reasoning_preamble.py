"""Regression test ensuring generated answers never leak LLM meta-reasoning preamble."""

from __future__ import annotations

from src.contracts import QueryPlan
from src.generation.config import GenerationConfig
from src.generation.generator import AnswerGenerator
from src.generation.protocols import EvidencePassage


class _LeakyFakeOllama:
    def is_available(self, *, timeout_sec: float = 1.5) -> bool:
        return True

    def generate(self, messages, **kwargs) -> str:
        return (
            "We are given one evidence passage [1] about Raft. "
            "The sub-query to cover is: How does Raft elect a leader? "
            "Raft elects a leader using randomized election timeouts and majority quorum votes. [1]"
        )


def test_attribution_guard_strips_meta_reasoning_preamble() -> None:
    plan = QueryPlan(
        original_query="How does Raft elect a leader?",
        resolved_query="How does Raft elect a leader?",
        sub_queries=("How does Raft elect a leader?",),
        is_followup=False,
        detected_lang="en",
        constraints=("Raft",),
    )
    ev = [
        EvidencePassage(
            chunk_id="c1",
            parent_id="p1",
            rel_path="01_distributed_systems.md",
            heading_path="Raft Consensus",
            text="Raft elects a leader using randomized election timeouts and majority quorum votes.",
            parent_text="Raft elects a leader using randomized election timeouts and majority quorum votes.",
            score=0.92,
            rerank_score=0.92,
        )
    ]
    gen = AnswerGenerator(
        config=GenerationConfig(mode="ollama", ollama_model="qwen3:4b"),
        ollama_client=_LeakyFakeOllama(),
    )
    ans = gen.generate(plan, ev)
    assert not ans.abstained
    assert "We are given" not in ans.answer
    assert "The sub-query" not in ans.answer
    assert "randomized election timeouts" in ans.answer
    assert "[1]" in ans.answer

