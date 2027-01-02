"""Types, configuration, and protocols for the query understanding layer."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from src.contracts import QueryPlan

MAX_QUERY_CHARS = 1000
MAX_SUB_QUERIES = 4

DetectedLang = Literal["en", "zh", "mixed"]
PlannerBackendMode = Literal["auto", "ollama", "rule"]


class QueryInputError(ValueError):
    """Raised when a user query is empty or exceeds the maximum character limit."""


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    """Single prior conversation turn with optional retrieval metadata."""

    question: str
    answer: str = ""
    heading_path: str = ""
    sibling_headings: tuple[str, ...] = ()
    cited_paths: tuple[str, ...] = ()


HistoryItem = ConversationTurn | tuple[str, str] | Mapping[str, object]
HistoryInput = Sequence[HistoryItem] | None


def _as_str_tuple(raw: object) -> tuple[str, ...]:
    if raw is None or isinstance(raw, (str, bytes)):
        return ()
    if isinstance(raw, Sequence):
        items: list[str] = []
        for entry in raw:
            if isinstance(entry, str):
                cleaned = entry.strip()
                if cleaned:
                    items.append(cleaned)
        return tuple(items)
    return ()


def normalize_history(history: HistoryInput) -> tuple[ConversationTurn, ...]:
    """Normalize legacy (q, a) tuples, dict turns, or ConversationTurn objects."""
    if not history:
        return ()
    turns: list[ConversationTurn] = []
    for item in history:
        if isinstance(item, ConversationTurn):
            if item.question.strip():
                turns.append(item)
        elif isinstance(item, tuple) and len(item) == 2:
            q_raw, a_raw = item
            q = str(q_raw).strip()
            if q:
                turns.append(ConversationTurn(question=q, answer=str(a_raw or "").strip()))
        elif isinstance(item, Mapping):
            q_val = item.get("question") or item.get("query") or ""
            q = str(q_val).strip()
            if not q:
                continue
            a = str(item.get("answer") or "").strip()
            hp = str(item.get("heading_path") or "").strip()
            sibs = _as_str_tuple(item.get("sibling_headings"))
            cited = _as_str_tuple(item.get("cited_paths"))
            turns.append(
                ConversationTurn(
                    question=q,
                    answer=a,
                    heading_path=hp,
                    sibling_headings=sibs,
                    cited_paths=cited,
                )
            )
    return tuple(turns)


def _env_str(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _env_float(name: str, default: float) -> float:
    raw = _env_str(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = _env_str(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True, slots=True)
class QueryPlannerConfig:
    """Configuration for QueryPlanner and its Ollama / rule backends."""

    backend: PlannerBackendMode = "auto"
    ollama_host: str = "http://localhost:11434"
    ollama_model: str = ""
    preferred_models: tuple[str, ...] = ("qwen3:4b", "qwen2.5:3b")
    timeout_sec: float = 3.0
    tags_timeout_sec: float = 0.5
    max_query_chars: int = MAX_QUERY_CHARS
    max_sub_queries: int = MAX_SUB_QUERIES

    @classmethod
    def from_env(cls) -> QueryPlannerConfig:
        raw_backend = _env_str("RAG_QUERY_PLANNER_BACKEND", "auto").lower()
        backend: PlannerBackendMode
        if raw_backend in ("auto", "ollama", "rule"):
            backend = raw_backend  # type: ignore[assignment]
        else:
            backend = "auto"
        max_chars = max(1, _env_int("RAG_QUERY_MAX_CHARS", MAX_QUERY_CHARS))
        timeout = max(0.1, _env_float("RAG_QUERY_TIMEOUT_SEC", 3.0))
        return cls(
            backend=backend,
            ollama_host=_env_str("OLLAMA_HOST", "http://localhost:11434"),
            ollama_model=_env_str("RAG_QUERY_OLLAMA_MODEL", ""),
            timeout_sec=timeout,
            max_query_chars=max_chars,
        )


class QueryPlannerBackend(Protocol):
    """Protocol implemented by query planning backends (Ollama JSON or zero-LLM rule)."""

    def plan(
        self,
        query: str,
        history: tuple[ConversationTurn, ...],
        *,
        detected_lang: DetectedLang,
        is_followup: bool,
        constraints: tuple[str, ...],
    ) -> QueryPlan | None: ...
