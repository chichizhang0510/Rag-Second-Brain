"""Query understanding layer: follow-up resolution, decomposition, constraints, and language detection."""

from __future__ import annotations

from src.contracts import QueryPlan
from src.query.constraints import extract_constraints
from src.query.language import detect_language
from src.query.ollama_backend import OllamaQueryPlannerBackend
from src.query.planner import QueryPlanner
from src.query.rule_backend import (
    RuleQueryPlannerBackend,
    decompose_query,
    is_followup_question,
    looks_multipart,
)
from src.query.types import (
    MAX_QUERY_CHARS,
    MAX_SUB_QUERIES,
    ConversationTurn,
    DetectedLang,
    HistoryInput,
    PlannerBackendMode,
    QueryInputError,
    QueryPlannerBackend,
    QueryPlannerConfig,
    normalize_history,
)

__all__ = [
    "ConversationTurn",
    "DetectedLang",
    "HistoryInput",
    "MAX_QUERY_CHARS",
    "MAX_SUB_QUERIES",
    "OllamaQueryPlannerBackend",
    "PlannerBackendMode",
    "QueryInputError",
    "QueryPlan",
    "QueryPlanner",
    "QueryPlannerBackend",
    "QueryPlannerConfig",
    "RuleQueryPlannerBackend",
    "decompose_query",
    "detect_language",
    "extract_constraints",
    "is_followup_question",
    "looks_multipart",
    "normalize_history",
]
