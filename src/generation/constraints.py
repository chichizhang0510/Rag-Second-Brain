"""Constraint conflict detection (numeric/unit mismatches and missing entities)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from src.contracts import QueryPlan
from src.generation.protocols import NormalizedPassage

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

# Bilingual technical aliases for entity-presence verification
_BILINGUAL_ALIASES: tuple[tuple[str, ...], ...] = (
    ("master theorem", "主定理"),
    ("karatsuba", "卡拉楚巴"),
    ("hashmap", "hash map", "哈希表", "散列表"),
    ("load factor", "装载因子", "负载因子"),
    ("red-black tree", "red black tree", "红黑树"),
    ("avl tree", "avl", "平衡二叉树"),
    ("floyd-warshall", "floyd warshall", "弗洛伊德"),
    ("modular inverse", "模逆元", "乘法逆元"),
    ("conjunctive normal form", "cnf", "合取范式"),
    ("two's complement", "twos complement", "补码", "二补码", "二进制补码"),
    ("longest common subsequence", "lcs", "最长公共子序列"),
    ("breadth-first search", "bfs", "广度优先"),
    ("depth-first search", "dfs", "深度优先"),
    ("radix sort", "基数排序"),
    ("counting sort", "计数排序"),
    ("selection sort", "选择排序"),
    ("insertion sort", "插入排序"),
    ("merge sort", "mergesort", "归并排序"),
    ("quick sort", "quicksort", "快速排序"),
    ("heap sort", "heapsort", "堆排序"),
    ("bucket sort", "桶排序"),
    ("bubble sort", "冒泡排序"),
    ("kv-cache", "kv cache", "键值缓存"),
    ("flashattention", "flash attention"),
    ("kruskal", "克鲁斯卡尔"),
    ("prim", "普里姆"),
    ("consistent hashing", "一致性哈希"),
    ("virtual node", "虚拟节点"),
    ("spinlock", "自旋锁"),
    ("mutex", "互斥锁"),
    ("b+ tree", "b+tree", "b+树", "b+ 树"),
    ("lsm-tree", "lsm tree", "lsm树", "lsm 树"),
    ("mvcc", "多版本并发控制"),
    ("jwt", "json web token"),
    ("pkce", "proof key for code exchange"),
    ("raft", "appendentries", "日志复制"),
    ("jr pass", "日本铁路通票"),
    ("pi-hole", "pihole"),
    ("idempotency", "幂等"),
    ("token bucket", "令牌桶"),
    ("sliding window", "滑动窗口"),
    ("deadlock", "死锁"),
    ("epoll",),
    ("http/2", "http2"),
    ("http/3", "http3"),
)


@dataclass(frozen=True, slots=True)
class ConstraintConflict:
    """One detected mismatch between a query constraint and the retrieved evidence."""

    asked: str
    found: str
    kind: Literal["numeric_mismatch", "entity_missing"]


_COMPARISON_QUERY_RE = re.compile(
    r"(?:\b(?:vs\.?|versus|compare|comparison|contrast|difference|differences|compared\s+to|rather\s+than)\b|"
    r"对比|比较|区别|异同|相较于|相比|优缺点)",
    re.IGNORECASE,
)


def _is_comparison_query(query: str) -> bool:
    return bool(_COMPARISON_QUERY_RE.search(query))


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
                f"(they only mention {c.found}), so I cannot answer that directly."
            )
        missing = [c for c in self.conflicts if c.kind == "entity_missing"]
        if missing:
            asked_str = ", ".join(c.asked for c in missing[:3])
            if lang == "zh":
                return f"知识库中未找到与“{asked_str}”直接匹配的依据，无法可靠回答该问题。"
            return f"Your notes do not contain direct evidence about {asked_str} to answer this question reliably."
        if lang == "zh":
            return "知识库中未找到足够依据回答该问题。"
        return "I could not find enough evidence in your notes to answer this question."


def _extract_num_units(text: str) -> list[tuple[str, str, str]]:
    """Return list of (canonical_unit, number_str, original_surface) from text."""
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


def _expand_aliases(term: str) -> tuple[str, ...]:
    norm = _normalize_surface(term)
    out = [norm]
    for group in _BILINGUAL_ALIASES:
        norm_group = [_normalize_surface(g) for g in group]
        if any(norm == g or (len(g) >= 3 and g in norm) for g in norm_group):
            for g in norm_group:
                if g not in out:
                    out.append(g)
    return tuple(out)


def _term_present_in_text(term: str, haystack_norm: str) -> bool:
    for alias in _expand_aliases(term):
        if alias and alias in haystack_norm:
            return True
    # Also check token-level presence for multi-word constraints (e.g., "Java HashMap")
    tokens = [t for t in _normalize_surface(term).split() if len(t) >= 3]
    if len(tokens) >= 2:
        if all(any(a in haystack_norm for a in _expand_aliases(tok)) for tok in tokens):
            return True
    return False


class ConstraintConflictChecker:
    """Checks numeric/unit constraints and explicit entity constraints against evidence."""

    def check(
        self,
        plan: QueryPlan,
        passages: list[NormalizedPassage],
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
        ev_num_units = _extract_num_units(combined_evidence)

        # Group evidence numbers by canonical unit
        ev_by_unit: dict[str, list[tuple[str, str]]] = {}
        for unit, num, surface in ev_num_units:
            ev_by_unit.setdefault(unit, []).append((num, surface))

        conflicts: list[ConstraintConflict] = []
        seen_conflicts: set[tuple[str, str]] = set()

        # 1. Numeric/unit conflict check on resolved_query + plan.constraints
        # Comparison-aware: when a comparison asks about multiple values for the same unit/protocol
        # (e.g., "TLS 1.3 vs TLS 1.2") and at least one asked value IS in evidence while another is absent,
        # emit a soft disclosure note instead of hard-killing the whole answer.
        is_comparison = _is_comparison_query(plan.resolved_query) or _is_comparison_query(plan.original_query)
        asked_by_unit: dict[str, list[tuple[str, str]]] = {}
        query_sources = [plan.resolved_query, *plan.constraints]
        for src in query_sources:
            for unit, asked_num, asked_surface in _extract_num_units(src):
                bucket = asked_by_unit.setdefault(unit, [])
                if all(n != asked_num for n, _ in bucket):
                    bucket.append((asked_num, asked_surface))

        soft_notes: list[str] = []
        for unit, asked_list in asked_by_unit.items():
            ev_entries = ev_by_unit.get(unit)
            if not ev_entries:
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

        # 2. Explicit plan.constraints entity presence check
        sub_queries = plan.sub_queries or (plan.resolved_query,)
        missing_by_subquery: dict[str, list[str]] = {sq: [] for sq in sub_queries}

        for constraint in plan.constraints:
            c_clean = constraint.strip()
            if not c_clean:
                continue
            # Skip pure numeric-unit constraints already handled above
            if _extract_num_units(c_clean):
                continue
            if not _term_present_in_text(c_clean, combined_norm):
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
                # Map missing constraint to whichever sub-query mentions it (or all if single)
                matched_any = False
                c_norm = _normalize_surface(c_clean)
                for sq in sub_queries:
                    if c_norm in _normalize_surface(sq):
                        missing_by_subquery[sq].append(c_clean)
                        matched_any = True
                if not matched_any and len(sub_queries) == 1:
                    missing_by_subquery[sub_queries[0]].append(c_clean)

        has_numeric = any(c.kind == "numeric_mismatch" for c in conflicts)
        # For a single-query question, a missing explicit entity constraint is a hard conflict.
        # For multi-part queries, a missing entity only blocks its sub-query unless ALL sub-queries are missing entities.
        entity_conflicts = [c for c in conflicts if c.kind == "entity_missing"]
        non_num_constraints = [c.strip() for c in plan.constraints if c.strip() and not _extract_num_units(c.strip())]
        present_entities = [c for c in non_num_constraints if _term_present_in_text(c, combined_norm)]
        if is_comparison and entity_conflicts and present_entities:
            # Comparison with one side present in notes -> soft note instead of hard conflict
            missing_str = ", ".join(c.asked for c in entity_conflicts)
            if plan.detected_lang == "zh":
                soft_notes.append(f"笔记中未提及 {missing_str}，以下仅基于笔记中已有内容作答。")
            else:
                soft_notes.append(f"Your notes do not mention {missing_str}; the answer below covers what is in your notes.")
            conflicts = [c for c in conflicts if c.kind != "entity_missing"]
            missing_by_subquery = {sq: [] for sq in sub_queries}
            has_all_entity_missing = False
        else:
            has_all_entity_missing = (
                len(sub_queries) == 1
                and any(c.kind == "entity_missing" for c in conflicts)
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
