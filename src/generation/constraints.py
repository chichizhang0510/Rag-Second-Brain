"""Constraint conflict detection (numeric/unit mismatches and missing entities).

Uses corpus-agnostic punctuation normalization plus multilingual embedding similarity
(when an embedding provider is available) instead of hard-coded term alias tables.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Literal

from src.contracts import QueryPlan
from src.generation.protocols import NormalizedPassage
from src.generation.text_utils import has_cjk

# Numeric + unit patterns (EN & ZH)
_EN_NUM_UNIT_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*[-\s]?\s*(days?|weeks?|months?|years?|hours?|hrs?|minutes?|mins?|"
    r"seconds?|secs?|ms|bits?|bytes?|kb|mb|gb|tb|percent|%|yen|jpy|usd|dollars?|eur|euros?|times?|x)\b",
    re.IGNORECASE,
)
_ZH_NUM_UNIT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(天|日|周|星期|个月|月|年|小时|分钟|秒|位|字节|倍|次|日元|美元|元|万)"
)
_VERSION_RE = re.compile(
    r"\b(http|tls|oauth|python|java|ipv|es|v|version)\s*[/\s-]?\s*(\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)

_UNIT_CANONICAL: dict[str, str] = {
    "day": "day", "days": "day", "天": "day", "日": "day",
    "week": "week", "weeks": "week", "周": "week", "星期": "week",
    "month": "month", "months": "month", "个月": "month", "月": "month",
    "year": "year", "years": "year", "年": "year",
    "hour": "hour", "hours": "hour", "hr": "hour", "hrs": "hour", "小时": "hour",
    "minute": "minute", "minutes": "minute", "min": "minute", "mins": "minute", "分钟": "minute",
    "second": "second", "seconds": "second", "sec": "second", "secs": "second", "秒": "second",
    "ms": "ms",
    "bit": "bit", "bits": "bit", "位": "bit",
    "byte": "byte", "bytes": "byte", "字节": "byte",
    "kb": "kb", "mb": "mb", "gb": "gb", "tb": "tb",
    "percent": "percent", "%": "percent",
    "yen": "jpy", "jpy": "jpy", "日元": "jpy",
    "usd": "usd", "dollar": "usd", "dollars": "usd", "美元": "usd",
    "eur": "eur", "euro": "eur", "euros": "eur",
    "time": "times", "times": "times", "x": "times", "倍": "times", "次": "times",
}

_COMPARISON_QUERY_RE = re.compile(
    r"(?:\b(?:vs\.?|versus|compare|comparison|contrast|difference|differences|compared\s+to|rather\s+than)\b|"
    r"对比|比较|区别|异同|相较于|相比|优缺点)",
    re.IGNORECASE,
)


def _is_comparison_query(query: str) -> bool:
    return bool(_COMPARISON_QUERY_RE.search(query))


@dataclass(frozen=True, slots=True)
class ConstraintConflict:
    """One detected mismatch between a query constraint and the retrieved evidence."""

    asked: str
    found: str
    kind: Literal["numeric_mismatch", "entity_missing"]


@dataclass(frozen=True, slots=True)
class ConstraintCheckResult:
    """Aggregate result of checking query constraints against retrieved evidence."""

    has_hard_conflict: bool
    conflicts: tuple[ConstraintConflict, ...]
    missing_by_subquery: dict[str, tuple[str, ...]]
    soft_notes: tuple[str, ...] = ()

    def format_conflict_message(self, lang: Literal["en", "zh", "mixed"]) -> str:
        """Build a clear, honest mismatch explanation in the question's language."""
        numeric = [c for c in self.conflicts if c.kind == "numeric_mismatch"]
        if numeric:
            c = numeric[0]
            if lang == "zh":
                return f"笔记中未找到关于“{c.asked}”的信息（笔记中仅提到“{c.found}”），因此无法直接回答该问题。"
            return (
                f"Your notes do not contain information for {c.asked} "
                f"(they only mention {c.found}), so this question cannot be answered directly."
            )
        missing = [c.asked for c in self.conflicts if c.kind == "entity_missing"]
        if missing:
            joined = ", ".join(missing)
            if lang == "zh":
                return f"笔记中未找到关于 {joined} 的直接内容，因此无法可靠回答该问题。"
            return f"Your notes do not contain direct evidence about {joined} to answer this question reliably."
        if lang == "zh":
            return "知识库中未找到足够依据回答该问题。"
        return "I could not find enough evidence in your notes to answer this question."


def _extract_num_units(text: str) -> list[tuple[str, str, str]]:
    """Return list of (canonical_unit, numeric_value, raw_surface) from text."""
    found: list[tuple[str, str, str]] = []
    for m in _EN_NUM_UNIT_RE.finditer(text):
        num = m.group(1)
        unit_raw = m.group(2).lower()
        canon = _UNIT_CANONICAL.get(unit_raw, unit_raw)
        found.append((canon, num, m.group(0).strip()))
    for m in _ZH_NUM_UNIT_RE.finditer(text):
        num = m.group(1)
        unit_raw = m.group(2)
        canon = _UNIT_CANONICAL.get(unit_raw, unit_raw)
        found.append((canon, num, m.group(0).strip()))
    for m in _VERSION_RE.finditer(text):
        proto = m.group(1).lower()
        ver = m.group(2)
        found.append((f"ver:{proto}", ver, m.group(0).strip()))
    return found


def _normalize_surface(s: str) -> str:
    return re.sub(r"[\s\-_]+", " ", s.lower()).strip()


def _compact_surface(s: str) -> str:
    """Fold whitespace, hyphens, slashes, and apostrophes for punctuation-agnostic matching."""
    return re.sub(r"[\s\-_/'’]+", "", s.lower()).strip()


def _term_present_surface(term: str, haystack_norm: str, haystack_compact: str) -> bool:
    norm = _normalize_surface(term)
    if norm and norm in haystack_norm:
        return True
    comp = _compact_surface(term)
    if len(comp) >= 2 and comp in haystack_compact:
        return True
    tokens = [t for t in norm.split() if len(t) >= 3]
    if len(tokens) >= 2:
        if all((tok in haystack_norm or _compact_surface(tok) in haystack_compact) for tok in tokens):
            return True
    return False


def _cosine(a: Any, b: Any) -> float:
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b, strict=False):
        fx = float(x)
        fy = float(y)
        dot += fx * fy
        na += fx * fx
        nb += fy * fy
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (math.sqrt(na) * math.sqrt(nb))))


def _semantic_entity_present(
    term: str,
    passages: list[NormalizedPassage],
    embedding_provider: Any | None,
    *,
    sim_threshold: float = 0.58,
) -> bool:
    """Corpus-agnostic cross-lingual entity verification via multilingual embeddings or cross-encoder."""
    term_cjk = has_cjk(term)
    # Only apply semantic fallback for cross-script pairs (CJK constraint vs Latin passage or vice versa).
    # Same-script missing explicit entities (e.g. an English acronym absent from English notes) remain conflicts.
    cross_script_passages = [p for p in passages[:3] if has_cjk(p.generation_text) != term_cjk]
    if not cross_script_passages:
        return False

    # Fast path: cross-script neural reranker already scored the top passage strongly
    for p in cross_script_passages[:2]:
        if (p.rerank_score or 0.0) >= 0.72:
            return True

    anchors: list[str] = []
    for p in cross_script_passages[:2]:
        if p.heading_path:
            anchors.append(p.heading_path)
        snippet = p.generation_text[:320].strip()
        if snippet:
            anchors.append(snippet)

    if embedding_provider is not None and anchors:
        embed_fn = getattr(embedding_provider, "embed", None)
        if callable(embed_fn):
            try:
                vecs = embed_fn([term, *anchors])
                if len(vecs) == len(anchors) + 1:
                    t_vec = vecs[0]
                    best_sim = max(_cosine(t_vec, av) for av in vecs[1:])
                    if best_sim >= sim_threshold:
                        return True
            except Exception:
                pass

    return False


class ConstraintConflictChecker:
    """Checks numeric/unit constraints and explicit entity constraints against evidence."""

    def check(
        self,
        plan: QueryPlan,
        passages: list[NormalizedPassage],
        *,
        embedding_provider: Any | None = None,
    ) -> ConstraintCheckResult:
        if not passages:
            return ConstraintCheckResult(
                has_hard_conflict=False,
                conflicts=(),
                missing_by_subquery={},
            )

        combined_evidence = "\n".join(
            f"{p.heading_path} {p.generation_text}" for p in passages
        )
        combined_norm = _normalize_surface(combined_evidence)
        combined_compact = _compact_surface(combined_evidence)
        ev_num_units = _extract_num_units(combined_evidence)

        ev_by_unit: dict[str, list[tuple[str, str]]] = {}
        for unit, num, surface in ev_num_units:
            ev_by_unit.setdefault(unit, []).append((num, surface))

        conflicts: list[ConstraintConflict] = []
        seen_conflicts: set[tuple[str, str]] = set()
        soft_notes: list[str] = []

        # 1. Comparison-aware numeric/unit conflict check
        is_comparison = _is_comparison_query(plan.resolved_query) or _is_comparison_query(plan.original_query)
        asked_by_unit: dict[str, list[tuple[str, str]]] = {}
        for src in [plan.resolved_query, *plan.constraints]:
            for unit, asked_num, asked_surface in _extract_num_units(src):
                bucket = asked_by_unit.setdefault(unit, [])
                if all(n != asked_num for n, _ in bucket):
                    bucket.append((asked_num, asked_surface))

        for unit, asked_list in asked_by_unit.items():
            ev_entries = ev_by_unit.get(unit)
            if not ev_entries:
                # If the query specifies an explicit duration/quantity/version constraint (e.g., 90-day, HTTP/1.0)
                # and the evidence has no matching numeric value for that unit (nor the number itself), flag mismatch.
                if unit in {"day", "week", "month", "year", "hour", "minute", "second", "ms", "kb", "mb", "gb", "tb"} or unit.startswith("ver:"):
                    for asked_num, asked_surface in asked_list:
                        if not re.search(rf"\b{re.escape(asked_num)}\b", combined_evidence):
                            key = ("numeric_mismatch", f"{unit}:{asked_num}")
                            if key not in seen_conflicts:
                                seen_conflicts.add(key)
                                conflicts.append(
                                    ConstraintConflict(
                                        asked=asked_surface,
                                        found="no matching value",
                                        kind="numeric_mismatch",
                                    )
                                )
                continue
            ev_nums = {n for n, _ in ev_entries}
            present_asked = [(n, surf) for n, surf in asked_list if n in ev_nums]
            missing_asked = [(n, surf) for n, surf in asked_list if n not in ev_nums]
            if not missing_asked:
                continue
            if (is_comparison or len(asked_list) >= 2) and present_asked:
                covered_str = ", ".join(surf for _, surf in present_asked)
                missing_str = ", ".join(surf for _, surf in missing_asked)
                if plan.detected_lang == "zh":
                    soft_notes.append(f"笔记中涵盖 {covered_str}，但未提到 {missing_str}。")
                else:
                    soft_notes.append(f"Your notes cover {covered_str}, but do not mention {missing_str}.")
                continue
            for asked_num, asked_surface in missing_asked:
                found_surface = ev_entries[0][1]
                key = ("numeric_mismatch", f"{unit}:{asked_num}")
                if key not in seen_conflicts:
                    seen_conflicts.add(key)
                    conflicts.append(
                        ConstraintConflict(
                            asked=asked_surface,
                            found=found_surface,
                            kind="numeric_mismatch",
                        )
                    )

        # 2. Explicit entity presence check (surface + general multilingual embedding fallback)
        sub_queries = plan.sub_queries or (plan.resolved_query,)
        missing_by_subquery: dict[str, list[str]] = {sq: [] for sq in sub_queries}
        present_entities: list[str] = []

        for constraint in plan.constraints:
            c_clean = constraint.strip()
            if not c_clean or _extract_num_units(c_clean):
                continue
            is_present = _term_present_surface(c_clean, combined_norm, combined_compact) or _semantic_entity_present(
                c_clean, passages, embedding_provider
            )
            if is_present:
                present_entities.append(c_clean)
                continue
            key = ("entity_missing", _normalize_surface(c_clean))
            if key not in seen_conflicts:
                seen_conflicts.add(key)
                conflicts.append(
                    ConstraintConflict(
                        asked=c_clean,
                        found="",
                        kind="entity_missing",
                    )
                )
            matched_any = False
            c_norm = _normalize_surface(c_clean)
            for sq in sub_queries:
                if c_norm in _normalize_surface(sq):
                    missing_by_subquery[sq].append(c_clean)
                    matched_any = True
            if not matched_any and len(sub_queries) == 1:
                missing_by_subquery[sub_queries[0]].append(c_clean)

        has_numeric = any(c.kind == "numeric_mismatch" for c in conflicts)
        # Missing explicit entities remain hard conflicts (even in comparisons like "Raft vs Paxos"
        # when Paxos is completely absent from the corpus) so unanswerable near-miss comparisons abstain.
        has_all_entity_missing = (
            len(sub_queries) == 1
            and any(c.kind == "entity_missing" for c in conflicts)
        ) or (
            len(sub_queries) > 1
            and any(c.kind == "entity_missing" for c in conflicts)
            and is_comparison
        ) or (
            len(sub_queries) > 1
            and all(bool(missing_by_subquery[sq]) for sq in sub_queries)
        )

        return ConstraintCheckResult(
            has_hard_conflict=has_numeric or has_all_entity_missing,
            conflicts=tuple(conflicts),
            missing_by_subquery={sq: tuple(vals) for sq, vals in missing_by_subquery.items() if vals},
            soft_notes=tuple(soft_notes),
        )
