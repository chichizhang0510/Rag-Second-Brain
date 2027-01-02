"""Lightweight conversation follow-up detector and query resolver (EN & ZH)."""

from __future__ import annotations

import re

_CITE_RE = re.compile(r"\[\d+\]")
_PREFIX_RE = re.compile(r"^(?:\(From Chinese notes\)\s*|（摘自英文笔记）)")

_SHORT_EXPANSION_RE = re.compile(
    r"^(?:"
    r"why\??|how\??|what else\??|tell me more\.?|elaborate\.?|more details\.?|go on\.?|continue\.?|"
    r"explain more\.?|can you explain more\??|and then\??|"
    r"为什么[？?]?|怎么实现[？?]?|展开说说[。.]?|详细说说[。.]?|还有呢[？?]?|继续[。.]?|具体说说[。.]?"
    r")$",
    re.IGNORECASE,
)

_EN_PRONOUN_RE = re.compile(
    r"\b(?:it|its|they|them|their|this|that|these|those|the other(?: one)?|other one|second one|first one|former|latter)\b",
    re.IGNORECASE,
)

_ZH_PRONOUN_RE = re.compile(r"(?:它们|它|这个|那个|这些|那些|前者|后者|另一个|另一种|那另一个|另一者)")


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def is_followup_question(question: str) -> bool:
    """Return True if the question is a short or anaphoric follow-up depending on prior context."""
    q = question.strip()
    if not q:
        return False
    if _SHORT_EXPANSION_RE.match(q):
        return True
    if _has_cjk(q):
        return len(q) <= 28 and bool(_ZH_PRONOUN_RE.search(q))
    words = q.split()
    return len(words) <= 14 and bool(_EN_PRONOUN_RE.search(q))


def resolve_followup_query(
    question: str,
    history: list[tuple[str, str]],
) -> str:
    """Expand a short or pronoun follow-up using the most recent conversation turn.

    Returns the original question unchanged when no prior turn exists or the question
    is already self-contained.
    """
    q = question.strip()
    if not q or not history or not is_followup_question(q):
        return q

    prev_q, prev_a = history[-1]
    prev_q_clean = prev_q.strip()
    prev_a_clean = _PREFIX_RE.sub("", _CITE_RE.sub("", prev_a or "")).strip()
    prev_a_clean = re.sub(r"\s+", " ", prev_a_clean)[:180]

    if _SHORT_EXPANSION_RE.match(q):
        if prev_a_clean:
            return f"{prev_q_clean} — {q} (context: {prev_a_clean})"
        return f"{prev_q_clean} — {q}"
    return f"{q} (regarding: {prev_q_clean})"
