"""Conversation follow-up detector and resolver delegating to src.query."""

from __future__ import annotations

from src.query import (
    QueryInputError,
    QueryPlanner,
    QueryPlannerConfig,
)
from src.query import is_followup_question as _is_followup_question

_DEFAULT_RULE_PLANNER = QueryPlanner(QueryPlannerConfig(backend="rule"))


def is_followup_question(question: str) -> bool:
    """Return True if the question is a short or anaphoric follow-up depending on prior context."""
    return _is_followup_question(question)


def resolve_followup_query(
    question: str,
    history: list[tuple[str, str]],
) -> str:
    """Expand a short or pronoun follow-up using the most recent conversation turn.

    Returns the original question unchanged when no prior turn exists or the question
    is already self-contained.
    """
    q = question.strip()
    if not q or not history or not _is_followup_question(q):
        return q
    try:
        return _DEFAULT_RULE_PLANNER.plan(q, history).resolved_query
    except QueryInputError:
        return q
