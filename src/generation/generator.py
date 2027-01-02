"""Track E AnswerGenerator: Ollama citation-grounded generation + CRAG + attribution guard."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from src.contracts import GroundedAnswer, QueryPlan
from src.generation.attribution import SentenceAttributionGuard
from src.generation.config import GenerationConfig
from src.generation.constraints import ConstraintConflictChecker
from src.generation.crag import CRAGRouter
from src.generation.extractive import EnhancedExtractiveGenerator
from src.generation.prompts import build_grounded_messages
from src.generation.protocols import (
    RerankerProtocol,
    RetrievedCandidate,
    normalize_candidate,
    resolve_reranker,
)
from src.generation.text_utils import abstain_message, strip_thinking
from src.llm_client.exceptions import LLMClientError
from src.llm_client.ollama_provider import OllamaChatLLM


@dataclass(frozen=True, slots=True)
class StreamChunk:
    """One streaming event yielded by AnswerGenerator.generate_stream() for SSE/CLI."""

    type: Literal["token", "final"]
    delta: str = ""
    result: GroundedAnswer | None = None


class AnswerGenerator:
    """Citation-grounded answer generator with CRAG routing, constraint checks, and attribution guard."""

    def __init__(
        self,
        *,
        config: GenerationConfig | None = None,
        reranker: RerankerProtocol | Any | None = None,
        ollama_client: OllamaChatLLM | Any | None = None,
        embedding_provider: Any | None = None,
    ) -> None:
        self.config = config or GenerationConfig.from_env()
        self.embedding_provider = embedding_provider
        self.reranker: RerankerProtocol = resolve_reranker(reranker)
        self.ollama_client: Any = ollama_client or OllamaChatLLM(
            model=self.config.ollama_model,
            host=self.config.ollama_host,
            timeout_sec=self.config.timeout_sec,
            connect_timeout_sec=self.config.connect_timeout_sec,
            temperature=self.config.temperature,
            disable_thinking=self.config.disable_thinking,
        )
        self.crag_router = CRAGRouter(self.config)
        self.constraint_checker = ConstraintConflictChecker()
        self.attribution_guard = SentenceAttributionGuard(self.config)
        self.extractive_generator = EnhancedExtractiveGenerator(self.config)

    def _abstain_answer(
        self,
        message: str,
        *,
        mode_used: Literal["ollama", "extractive"],
        sub_query_coverage: dict[str, bool],
        latency_ms: dict[str, float],
    ) -> GroundedAnswer:
        return GroundedAnswer(
            answer=message,
            abstained=True,
            evidence_level="abstain",
            mode_used=mode_used,
            citations=(),
            sentence_attribution=(),
            sub_query_coverage=sub_query_coverage,
            latency_ms=latency_ms,
        )

    def _should_try_ollama(self) -> bool:
        return self.config.mode in {"auto", "ollama"}

    def _call_ollama(
        self,
        messages: list[dict[str, str]],
        *,
        on_token: Callable[[str], None] | None = None,
    ) -> str:
        """Call Ollama (streaming when on_token is provided), stripping any thinking output."""
        if on_token is not None and hasattr(self.ollama_client, "generate_stream"):
            parts: list[str] = []
            for delta in self.ollama_client.generate_stream(
                messages,
                model=self.config.ollama_model,
                temperature=self.config.temperature,
                max_tokens=self.config.max_tokens,
                timeout_sec=self.config.timeout_sec,
                on_token=on_token,
            ):
                parts.append(delta)
            return strip_thinking("".join(parts))

        raw = self.ollama_client.generate(
            messages,
            model=self.config.ollama_model,
            temperature=self.config.temperature,
            max_tokens=self.config.max_tokens,
            timeout_sec=self.config.timeout_sec,
        )
        cleaned = strip_thinking(raw)
        if on_token is not None and cleaned:
            on_token(cleaned)
        return cleaned

    def generate(
        self,
        plan: QueryPlan,
        evidence: Sequence[RetrievedCandidate],
        *,
        on_token: Callable[[str], None] | None = None,
        previous_answer: str = "",
    ) -> GroundedAnswer:
        """Generate a citation-grounded, attribution-verified GroundedAnswer."""
        t0 = time.perf_counter()
        latency_ms: dict[str, float] = {}
        sub_queries = plan.sub_queries if plan.sub_queries else (plan.resolved_query,)

        normalized = [normalize_candidate(c, idx) for idx, c in enumerate(evidence)]

        # 1. Constraint conflict check (numeric/unit mismatches & missing explicit entities)
        t_cc = time.perf_counter()
        if self.config.enable_constraint_check:
            constraint_result = self.constraint_checker.check(plan, normalized, embedding_provider=self.embedding_provider)
        else:
            constraint_result = None
        latency_ms["constraint_check"] = round((time.perf_counter() - t_cc) * 1000.0, 2)

        # 2. CRAG three-way evidence routing
        t_crag = time.perf_counter()
        crag_decision = self.crag_router.route(
            plan,
            normalized,
            self.reranker,
            missing_by_subquery=constraint_result.missing_by_subquery if constraint_result else None,
            embedding_provider=self.embedding_provider,
        )
        latency_ms["crag"] = round((time.perf_counter() - t_crag) * 1000.0, 2)

        # Hard constraint conflict (e.g. 14-day asked vs 7-day in notes) -> honest abstention
        if constraint_result is not None and constraint_result.has_hard_conflict:
            latency_ms["generate"] = 0.0
            latency_ms["verify"] = 0.0
            latency_ms["total"] = round((time.perf_counter() - t0) * 1000.0, 2)
            msg = constraint_result.format_conflict_message(plan.detected_lang)
            if on_token is not None:
                on_token(msg)
            return self._abstain_answer(
                msg,
                mode_used="extractive",
                sub_query_coverage={sq: False for sq in sub_queries},
                latency_ms=latency_ms,
            )

        # CRAG Incorrect -> abstain immediately without wasting LLM generation time
        if crag_decision.route == "incorrect":
            latency_ms["generate"] = 0.0
            latency_ms["verify"] = 0.0
            latency_ms["total"] = round((time.perf_counter() - t0) * 1000.0, 2)
            msg = abstain_message(plan.detected_lang)
            if on_token is not None:
                on_token(msg)
            return self._abstain_answer(
                msg,
                mode_used="extractive",
                sub_query_coverage=crag_decision.sub_query_coverage,
                latency_ms=latency_ms,
            )

        # 3. Draft generation (Ollama preferred, automatic fallback to enhanced extractive)
        t_gen = time.perf_counter()
        mode_used: Literal["ollama", "extractive"] = "extractive"
        draft_answer = ""

        if self._should_try_ollama():
            messages = build_grounded_messages(
                plan,
                crag_decision,
                max_passage_chars=self.config.max_passage_chars,
            )
            try:
                draft_answer = self._call_ollama(messages, on_token=on_token)
                if draft_answer.strip():
                    mode_used = "ollama"
            except (LLMClientError, TimeoutError, ConnectionError, OSError):
                draft_answer = ""

        if not draft_answer.strip():
            mode_used = "extractive"
            draft_answer = self.extractive_generator.generate_draft(plan, crag_decision, self.reranker, embedding_provider=self.embedding_provider, previous_answer=previous_answer)
            if on_token is not None and draft_answer:
                on_token(draft_answer)

        latency_ms["generate"] = round((time.perf_counter() - t_gen) * 1000.0, 2)

        if not draft_answer.strip() or draft_answer.strip() == abstain_message(plan.detected_lang):
            latency_ms["verify"] = 0.0
            latency_ms["total"] = round((time.perf_counter() - t0) * 1000.0, 2)
            return self._abstain_answer(
                abstain_message(plan.detected_lang),
                mode_used=mode_used,
                sub_query_coverage=crag_decision.sub_query_coverage,
                latency_ms=latency_ms,
            )

        if constraint_result is not None and constraint_result.soft_notes:
            extra_notes = " ".join(constraint_result.soft_notes)
            if extra_notes not in draft_answer:
                draft_answer = f"{draft_answer.rstrip()} {extra_notes}"
                if on_token is not None:
                    on_token(f" {extra_notes}")

        # 4. Sentence-level attribution guard & citation compaction
        t_ver = time.perf_counter()
        has_any_conflict = bool(constraint_result and constraint_result.conflicts)
        attr = self.attribution_guard.verify(
            draft_answer,
            crag_decision,
            self.reranker,
            lang=plan.detected_lang,
            has_any_conflict=has_any_conflict,
            embedding_provider=self.embedding_provider,
            mode_used=mode_used,
        )
        latency_ms["verify"] = round((time.perf_counter() - t_ver) * 1000.0, 2)
        latency_ms["total"] = round((time.perf_counter() - t0) * 1000.0, 2)

        # Ensure uncovered sub-queries are explicitly disclosed in ambiguous partial answers
        final_answer = attr.answer
        if (
            not attr.abstained
            and crag_decision.route == "ambiguous"
            and crag_decision.uncovered_sub_queries
        ):
            missing_mentioned = any(
                sq.lower()[:20] in final_answer.lower()
                for sq in crag_decision.uncovered_sub_queries
            )
            if not missing_mentioned:
                joined = "; ".join(crag_decision.uncovered_sub_queries)
                if plan.detected_lang == "zh":
                    final_answer = f"{final_answer} 笔记中未涵盖以下部分：{joined}。"
                else:
                    final_answer = f"{final_answer} Your notes do not cover: {joined}."

        return GroundedAnswer(
            answer=final_answer,
            abstained=attr.abstained,
            evidence_level=attr.evidence_level,
            mode_used=mode_used,
            citations=attr.citations,
            sentence_attribution=attr.sentence_attribution,
            sub_query_coverage=crag_decision.sub_query_coverage,
            latency_ms=latency_ms,
        )

    def generate_stream(
        self,
        plan: QueryPlan,
        evidence: Sequence[RetrievedCandidate],
        *,
        previous_answer: str = "",
    ) -> Iterator[StreamChunk]:
        """Yield token StreamChunks for SSE followed by a final GroundedAnswer StreamChunk."""
        buffered: list[str] = []

        def _collect(delta: str) -> None:
            buffered.append(delta)

        # For true live token streaming with Ollama, stream directly when Ollama is used
        t0 = time.perf_counter()
        latency_ms: dict[str, float] = {}
        sub_queries = plan.sub_queries if plan.sub_queries else (plan.resolved_query,)
        normalized = [normalize_candidate(c, idx) for idx, c in enumerate(evidence)]

        t_cc = time.perf_counter()
        constraint_result = (
            self.constraint_checker.check(plan, normalized)
            if self.config.enable_constraint_check
            else None
        )
        latency_ms["constraint_check"] = round((time.perf_counter() - t_cc) * 1000.0, 2)

        t_crag = time.perf_counter()
        crag_decision = self.crag_router.route(
            plan,
            normalized,
            self.reranker,
            missing_by_subquery=constraint_result.missing_by_subquery if constraint_result else None,
            embedding_provider=self.embedding_provider,
        )
        latency_ms["crag"] = round((time.perf_counter() - t_crag) * 1000.0, 2)

        if constraint_result is not None and constraint_result.has_hard_conflict:
            msg = constraint_result.format_conflict_message(plan.detected_lang)
            latency_ms["generate"] = 0.0
            latency_ms["verify"] = 0.0
            latency_ms["total"] = round((time.perf_counter() - t0) * 1000.0, 2)
            yield StreamChunk(type="token", delta=msg)
            yield StreamChunk(
                type="final",
                result=self._abstain_answer(
                    msg,
                    mode_used="extractive",
                    sub_query_coverage={sq: False for sq in sub_queries},
                    latency_ms=latency_ms,
                ),
            )
            return

        if crag_decision.route == "incorrect":
            msg = abstain_message(plan.detected_lang)
            latency_ms["generate"] = 0.0
            latency_ms["verify"] = 0.0
            latency_ms["total"] = round((time.perf_counter() - t0) * 1000.0, 2)
            yield StreamChunk(type="token", delta=msg)
            yield StreamChunk(
                type="final",
                result=self._abstain_answer(
                    msg,
                    mode_used="extractive",
                    sub_query_coverage=crag_decision.sub_query_coverage,
                    latency_ms=latency_ms,
                ),
            )
            return

        t_gen = time.perf_counter()
        mode_used: Literal["ollama", "extractive"] = "extractive"
        draft_answer = ""

        if self._should_try_ollama():
            messages = build_grounded_messages(
                plan,
                crag_decision,
                max_passage_chars=self.config.max_passage_chars,
            )
            try:
                if hasattr(self.ollama_client, "generate_stream"):
                    for delta in self.ollama_client.generate_stream(
                        messages,
                        model=self.config.ollama_model,
                        temperature=self.config.temperature,
                        max_tokens=self.config.max_tokens,
                        timeout_sec=self.config.timeout_sec,
                    ):
                        buffered.append(delta)
                        yield StreamChunk(type="token", delta=delta)
                    draft_answer = strip_thinking("".join(buffered))
                else:
                    draft_answer = self._call_ollama(messages, on_token=_collect)
                    for delta in buffered:
                        yield StreamChunk(type="token", delta=delta)
                if draft_answer.strip():
                    mode_used = "ollama"
            except (LLMClientError, TimeoutError, ConnectionError, OSError):
                draft_answer = ""

        if not draft_answer.strip():
            mode_used = "extractive"
            draft_answer = self.extractive_generator.generate_draft(plan, crag_decision, self.reranker, embedding_provider=self.embedding_provider, previous_answer=previous_answer)
            yield StreamChunk(type="token", delta=draft_answer)

        latency_ms["generate"] = round((time.perf_counter() - t_gen) * 1000.0, 2)

        t_ver = time.perf_counter()
        has_any_conflict = bool(constraint_result and constraint_result.conflicts)
        attr = self.attribution_guard.verify(
            draft_answer,
            crag_decision,
            self.reranker,
            lang=plan.detected_lang,
            has_any_conflict=has_any_conflict,
            embedding_provider=self.embedding_provider,
            mode_used=mode_used,
        )
        latency_ms["verify"] = round((time.perf_counter() - t_ver) * 1000.0, 2)
        latency_ms["total"] = round((time.perf_counter() - t0) * 1000.0, 2)

        final_answer = attr.answer
        if (
            not attr.abstained
            and crag_decision.route == "ambiguous"
            and crag_decision.uncovered_sub_queries
        ):
            missing_mentioned = any(
                sq.lower()[:20] in final_answer.lower()
                for sq in crag_decision.uncovered_sub_queries
            )
            if not missing_mentioned:
                joined = "; ".join(crag_decision.uncovered_sub_queries)
                if plan.detected_lang == "zh":
                    final_answer = f"{final_answer} 笔记中未涵盖以下部分：{joined}。"
                else:
                    final_answer = f"{final_answer} Your notes do not cover: {joined}."

        yield StreamChunk(
            type="final",
            result=GroundedAnswer(
                answer=final_answer,
                abstained=attr.abstained,
                evidence_level=attr.evidence_level,
                mode_used=mode_used,
                citations=attr.citations,
                sentence_attribution=attr.sentence_attribution,
                sub_query_coverage=crag_decision.sub_query_coverage,
                latency_ms=latency_ms,
            ),
        )
