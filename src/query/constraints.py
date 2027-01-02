"""Deterministic extraction of numeric, complexity, language, and entity constraints."""

from __future__ import annotations

import re

# 1. Asymptotic complexity expressions: O(n log n), O(min(n, m)), O(n^1.585), Θ(n), Ω(1)
_BIG_O_RE = re.compile(
    r"(?:\b[OΘΩ]\s*\((?:[^()]*|\([^()]*\))+\))",
)

# 2. IPv4 addresses (e.g. 1.1.1.1)
_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")

# 3. Versioned protocols / standards (e.g. HTTP/2, OAuth 2.0 PKCE, TLS 1.3, IPv6)
_PROTOCOL_VER_RE = re.compile(
    r"\b(?:HTTP/\d+(?:\.\d+)?|OAuth\s*\d+(?:\.\d+)?(?:\s+PKCE)?|TLS\s*\d+(?:\.\d+)?|IPv[46]|SHA-?\d+|AES-?\d+)\b",
    re.IGNORECASE,
)

# 4. English numbers with units / durations / bit-widths / currencies
_EN_NUM_UNIT_RE = re.compile(
    r"\b\d+(?:,\d{3})*(?:\.\d+)?(?:\s*-\s*|\s+)"
    r"(?:days?|weeks?|months?|years?|hours?|hrs?|minutes?|mins?|seconds?|secs?|ms|us|ns|"
    r"bits?|bytes?|kb|mb|gb|tb|yen|usd|eur|dollars?|percent|nodes?|hops?|ways?|levels?|passes?)\b",
    re.IGNORECASE,
)

# 5. Compact English number+unit (e.g. 30ms, 100MB, 50%, 2x)
_EN_COMPACT_UNIT_RE = re.compile(
    r"\b\d+(?:\.\d+)?(?:ms|us|ns|kb|mb|gb|tb|ghz|mhz|%|x)\b",
    re.IGNORECASE,
)

# 6. Chinese numbers with units / durations / bit-widths
_ZH_NUM_UNIT_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:天|日|周|个月|月|年|小时|分钟|秒|毫秒|位|字节|倍|个节点|层|元|日元|美元)"
)

# 7. Decimal numbers or numeric ranges (e.g. 0.75, 0.5~0.75)
_DECIMAL_RE = re.compile(r"\b\d+\.\d+(?:\s*[~\-]\s*\d+\.\d+)?\b")

# 8. Programming language + construct/type (e.g. Java HashMap, Python dict, C++ std::map)
_LANG_CONSTRUCT_RE = re.compile(
    r"\b(?:Java|Python|C\+\+|C#|Go|Golang|Rust|TypeScript|JavaScript|SQL|Kotlin|Swift)"
    r"\s+[A-Za-z_][A-Za-z0-9_.:+-]*\b"
)

# 9. Special technical names / hyphenated entities / CamelCase / acronyms
_SPECIAL_TECH_RE = re.compile(
    r"(?:\bB\+\s*trees?\b|\bB-trees?\b|\bLSM-Trees?\b|\bPi-hole\b|"
    r"\btwo's\s+complement\b|\bJR\s+Pass\b|\bFloyd-Warshall\b|"
    r"\bBellman-Ford\b|\bKruskal(?:'s)?\b|\bPrim(?:'s)?\b|\bKaratsuba(?:'s)?\b|"
    r"\bDijkstra(?:'s)?\b|\bMaster\s+Theorem\b)",
    re.IGNORECASE,
)

_CAMEL_CASE_RE = re.compile(r"\b[A-Z][a-z]+[A-Z][A-Za-z0-9]*\b")

_ACRONYM_RE = re.compile(r"\b[A-Z]{2,}(?:[0-9]+)?\b")

_SNAKE_IDENT_RE = re.compile(r"\b[a-z][a-z0-9]{1,20}(?:_[a-z0-9]{2,20})+\b")
_TITLE_PHRASE_RE = re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+\b")

_EN_STOP_ACRONYMS = frozenset({
    "AND",
    "THE",
    "FOR",
    "NOT",
    "ARE",
    "WAS",
    "HOW",
    "WHY",
    "WHAT",
    "WHEN",
    "WHO",
    "YES",
    "NO",
    "OR",
    "IF",
    "IN",
    "OF",
    "TO",
    "IS",
    "IT",
    "VS",
})

_TITLE_STOP_FIRST = frozenset({
    "What",
    "When",
    "Where",
    "Why",
    "How",
    "Which",
    "Who",
    "Compare",
    "Explain",
    "Describe",
    "Tell",
    "List",
    "Give",
    "Does",
    "Do",
    "Is",
    "Are",
    "Can",
    "Could",
    "Should",
    "Would",
    "The",
    "This",
    "That",
    "These",
    "Those",
    "In",
    "On",
    "For",
    "If",
    "And",
    "Or",
})

# 10. Chinese technical entities and color/state qualifiers
_ZH_TECH_TERMS = (
    "模逆元",
    "补码",
    "滚动数组",
    "装载因子",
    "红黑树",
    "平衡二叉搜索树",
    "二叉搜索树",
    "哈希表",
    "虚拟节点",
    "一致性哈希",
    "快照隔离",
    "日志复制",
    "领导者选举",
    "负载均衡",
    "主定理",
    "时间复杂度",
    "空间复杂度",
    "负权环",
    "拉链法",
    "开放寻址",
    "基数排序",
    "快速排序",
    "归并排序",
    "堆排序",
    "最小生成树",
    "黄色",
    "红色",
    "绿色",
    "蓝色",
    "橙色",
)

_ZH_TECH_RE = re.compile("|".join(re.escape(t) for t in _ZH_TECH_TERMS))


def _clean_item(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip().strip(".,;:!?？。，；：\"'[]"))


def _dedupe_constraints(candidates: list[str]) -> tuple[str, ...]:
    """Deduplicate constraints preserving order and dropping strict redundant substrings."""
    seen_lower: set[str] = set()
    unique: list[str] = []
    for item in candidates:
        cleaned = _clean_item(item)
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen_lower:
            continue
        seen_lower.add(key)
        unique.append(cleaned)

    # Drop a shorter constraint if it is a strict word/substring of a longer already-extracted one
    # (e.g. keep "Java HashMap" and drop bare "HashMap"; keep "OAuth 2.0 PKCE" and drop bare "PKCE")
    result: list[str] = []
    lower_all = [u.lower() for u in unique]
    for idx, item in enumerate(unique):
        low = lower_all[idx]
        covered = False
        for jdx, other_low in enumerate(lower_all):
            if idx == jdx or len(other_low) <= len(low):
                continue
            if low in other_low:
                # Ensure boundary match for ASCII tokens so "bit" isn't shadowed arbitrarily
                if low.isascii():
                    if re.search(rf"(?<![a-z0-9]){re.escape(low)}(?![a-z0-9])", other_low):
                        covered = True
                        break
                else:
                    covered = True
                    break
        if not covered:
            result.append(item)
    return tuple(result)


def extract_constraints(text: str) -> tuple[str, ...]:
    """Extract numeric, complexity, language, and named-entity constraints from text."""
    if not text or not text.strip():
        return ()

    found: list[str] = []

    for pattern in (
        _BIG_O_RE,
        _IPV4_RE,
        _PROTOCOL_VER_RE,
        _EN_NUM_UNIT_RE,
        _EN_COMPACT_UNIT_RE,
        _ZH_NUM_UNIT_RE,
        _LANG_CONSTRUCT_RE,
        _SPECIAL_TECH_RE,
        _CAMEL_CASE_RE,
    ):
        for match in pattern.finditer(text):
            found.append(match.group(0))

    # Decimals that aren't part of IPv4 or protocol versions
    for match in _DECIMAL_RE.finditer(text):
        found.append(match.group(0))

    for match in _ACRONYM_RE.finditer(text):
        tok = match.group(0)
        if tok not in _EN_STOP_ACRONYMS:
            found.append(tok)

    for match in _TITLE_PHRASE_RE.finditer(text):
        phrase = match.group(0)
        first_word = phrase.split()[0]
        if first_word not in _TITLE_STOP_FIRST:
            found.append(phrase)

    for match in _ZH_TECH_RE.finditer(text):
        found.append(match.group(0))

    found.extend(m.group(0) for m in _SNAKE_IDENT_RE.finditer(text))
    return _dedupe_constraints(found)
