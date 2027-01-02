"""QueryPlanner facade combining fast-path skipping, Ollama JSON mode, and rule fallback."""

from __future__ import annotations

from src.contracts import QueryPlan
from src.query.constraints import extract_constraints
from src.query.language import detect_language
from src.query.ollama_backend import OllamaQueryPlannerBackend
from src.query.rule_backend import (
    RuleQueryPlannerBackend,
    is_followup_question,
    looks_multipart,
)
from src.query.types import (
    MAX_QUERY_CHARS,
    HistoryInput,
    QueryInputError,
    QueryPlannerBackend,
    QueryPlannerConfig,
    normalize_history,
)


def validate_query_text(query: str, max_query_chars: int = MAX_QUERY_CHARS) -> str:
    """Validate and normalize query text without running retrieval or query planning."""
    if not isinstance(query, str):
        raise QueryInputError("Query must be a string.")
    q = query.strip()
    if not q:
        raise QueryInputError("Query must not be empty.")
    if len(q) > max_query_chars:
        raise QueryInputError(
            f"Query exceeds maximum length of {max_query_chars} characters "
            f"(got {len(q)})."
        )
    return q


class QueryPlanner:
    """Plan retrieval queries with follow-up resolution, decomposition, and constraint extraction."""

    def __init__(
        self,
        config: QueryPlannerConfig | None = None,
        *,
        llm_backend: QueryPlannerBackend | None = None,
        rule_backend: RuleQueryPlannerBackend | None = None,
    ) -> None:
        self.config = config or QueryPlannerConfig()
        self._rule_backend = rule_backend or RuleQueryPlannerBackend(
            max_sub_queries=self.config.max_sub_queries
        )
        if llm_backend is not None:
            self._llm_backend: QueryPlannerBackend | None = llm_backend
        elif self.config.backend in ("auto", "ollama"):
            self._llm_backend = OllamaQueryPlannerBackend(self.config)
        else:
            self._llm_backend = None

    def plan(self, query: str, history: HistoryInput = None) -> QueryPlan:
        """Analyze query and optional history, returning a structured QueryPlan."""
        q = validate_query_text(query, self.config.max_query_chars)

        detected_lang = detect_language(q)
        constraints = extract_constraints(q)
        turns = normalize_history(history)
        followup = bool(turns) and is_followup_question(q, history=turns)
        multipart = looks_multipart(q)

        # Standalone single questions skip rewriting completely (~0 ms)
        if not followup and not multipart:
            return QueryPlan(
                original_query=q,
                resolved_query=q,
                sub_queries=(q,),
                is_followup=False,
                detected_lang=detected_lang,
                constraints=constraints,
            )

        if self.config.backend in ("auto", "ollama") and self._llm_backend is not None:
            llm_plan = self._llm_backend.plan(
                q,
                turns,
                detected_lang=detected_lang,
                is_followup=followup,
                constraints=constraints,
            )
            if llm_plan is not None:
                return llm_plan

        return self._rule_backend.plan(
            q,
            turns,
            detected_lang=detected_lang,
            is_followup=followup,
            constraints=constraints,
        )
