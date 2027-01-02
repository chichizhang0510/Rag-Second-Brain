"""Zero-LLM rule-based query planner: follow-up resolution and multi-part decomposition."""

from __future__ import annotations

import re

from src.contracts import QueryPlan
from src.query.constraints import extract_constraints
from src.query.types import ConversationTurn, DetectedLang

_CITE_RE = re.compile(r"\[\d+\]")
_PREFIX_RE = re.compile(r"^(?:\(From Chinese notes\)\s*|（摘自英文笔记）)")

# Short expansion / elaboration follow-ups
_EN_EXPANSION_RE = re.compile(
    r"^(?:what else|tell me more|elaborate|more details?|go on|continue|"
    r"explain more|can you explain more|anything else|expand on (?:that|this|it)|"
    r"and then|give (?:me )?(?:an? )?examples?)[?.!\s]*$",
    re.IGNORECASE,
)

_ZH_EXPANSION_RE = re.compile(
    r"^(?:展开说说|详细说说|还有呢|继续|具体说说|多说一点|详细解释一下|"
    r"能详细说说吗|举个例子|还有其他(?:的)?吗)[？?。.!！\s]*$"
)

# Short causal / mechanism follow-ups
_EN_CAUSAL_RE = re.compile(r"^(why|how)(?:\s+(?:so|is that|does that work))?[?.!\s]*$", re.IGNORECASE)
_ZH_CAUSAL_RE = re.compile(r"^(为什么|怎么实现|原理是什么|怎么做到的|为啥)[？?。.!！\s]*$")

# "The other one" / alternative sibling follow-ups
_EN_OTHER_RE = re.compile(
    r"^(?:and\s+|what about\s+|how about\s+)?(?:the\s+)?other(?:\s+(?:one|algorithm|method|approach|option|type|tree|structure))?[?.!\s]*$",
    re.IGNORECASE,
)
_ZH_OTHER_RE = re.compile(
    r"^(?:那|还有)?(?:另|另外)(?:一个|一种|一者|一个算法|一种方法)(?:呢|是什么|怎么工作|怎么样)?[？?。.!！\s]*$"
)

# Anaphoric pronouns (EN & ZH)
_EN_PRONOUN_RE = re.compile(
    r"\b(?:it|its|they|them|their|this|that|these|those|"
    r"the other(?: one)?|other one|second one|first one|former|latter)\b",
    re.IGNORECASE,
)

# Dummy-it idioms that do NOT indicate a follow-up (e.g. "When is it better to use X?")
_EN_DUMMY_IT_RE = re.compile(
    r"\bit\s+(?:is|was)?\s*(?:better|worse|possible|impossible|necessary|important|"
    r"safe|hard|easy|useful|preferable|recommended|valid|required)\s+(?:to|that|for)\b",
    re.IGNORECASE,
)

_ZH_PRONOUN_RE = re.compile(
    r"(?:它们|它|这个|那个|这些|那些|前者|后者|另一个|另一种|那另一个|另一者|该算法|该方法|这种|那种)"
)

_EN_ELLIPTIC_PREFIX_RE = re.compile(r"^(?:and\s+|what about\s+|how about\s+)", re.IGNORECASE)
_ZH_ELLIPTIC_RE = re.compile(r"^(?:那|如果|要是)?.{1,18}呢[？?]?$")
_ZH_IMPLICIT_FOLLOWUP_RE = re.compile(
    r"(?:会怎样|会怎么样|怎么办|怎么处理|怎么解决|如何处理|如何优化|怎么优化|"
    r"时间复杂度|空间复杂度|优缺点|局限性|有什么限制|适用场景|什么时候失效|为什么不行|呢[？?]?$)"
)
_EN_IMPLICIT_FOLLOWUP_RE = re.compile(
    r"^(?:what\s+if|how\s+if|when\s+does|time\s+complexity|space\s+complexity|"
    r"any\s+(?:drawbacks?|limitations?|trade-?offs?|caveats?)|"
    r"pros\s+and\s+cons|worst\s+case|best\s+case|edge\s+cases?)",
    re.IGNORECASE,
)

# Atomic "X and Y" phrases that should NOT be split into sub-queries
_ATOMIC_AND_PAIRS = frozenset({
    "pros and cons",
    "read and write",
    "reads and writes",
    "time and space",
    "input and output",
    "keys and values",
    "key and value",
    "client and server",
    "sender and receiver",
    "leader and follower",
    "parent and child",
    "push and pull",
    "encode and decode",
    "encrypt and decrypt",
    "insert and delete",
    "get and set",
    "start and end",
    "min and max",
    "true and false",
    "rows and columns",
    "nodes and edges",
    "vertices and edges",
    "prefix and suffix",
    "headers and body",
    "terms and elections",
    "locks and latches",
})

# Multi-clause splitters
_EN_CLAUSE_SPLIT_RE = re.compile(
    r"(?:\s*[,;]\s+and\s+|\s*;\s+|\s+and\s+(?=(?:explain|describe|how|what|why|when|where|compare|list|give|also)\b))",
    re.IGNORECASE,
)
_ZH_CLAUSE_SPLIT_RE = re.compile(r"(?:[；;]|，\s*(?:并|并且|以及|同时|还有|再解释|再说说|另外)|\s+以及\s+)")

# Comparison patterns
_EN_COMPARE_RE = re.compile(
    r"^(?:compare|contrast|what\s+(?:is|are)\s+the\s+(?:difference|differences|trade-?offs?)\s+between)\s+"
    r"(.+?)\s+(?:vs\.?|versus|and|with|to)\s+(.+?)(?:\s+in\s+terms\s+of\s+(.+))?[?.!\s]*$",
    re.IGNORECASE,
)
_EN_BARE_VS_RE = re.compile(r"^(.+?)\s+(?:vs\.?|versus)\s+(.+?)[?.!\s]*$", re.IGNORECASE)
_ZH_COMPARE_RE = re.compile(
    r"^(?:比较|对比|请比较|请对比)?(.+?)(?:和|与|跟|vs\.?)(.+?)(?:的区别|有什么区别|的异同|对比|比较|的优缺点)[？?。!\s]*$",
    re.IGNORECASE,
)

# Comma / enumeration list patterns
_EN_LIST_STEM_RE = re.compile(
    r"^(explain|describe|compare|summarize|outline|what (?:is|are)|how (?:do|does))\s+(.+?)[?.!\s]*$",
    re.IGNORECASE,
)
_ZH_LIST_STEM_RE = re.compile(
    r"^(介绍一下|介绍|解释一下|解释|说明一下|说明|什么是|对比|比较)(.+?)[？?。!\s]*$"
)

# Shared-stem "X and Y" pattern
_EN_SHARED_AND_RE = re.compile(
    r"^((?:what\s+(?:is|are)|how\s+(?:do|does)|explain|describe)\s+(?:the\s+[\w\s-]+?\s+of\s+)?)"
    r"([A-Za-z0-9_+.#\-\s]{2,40}?)\s+and\s+([A-Za-z0-9_+.#\-\s]{2,40}?)[?.!\s]*$",
    re.IGNORECASE,
)
_ZH_SHARED_AND_RE = re.compile(
    r"^(.{1,20}?)(?:和|与|以及)(.{1,20}?)(分别.+?|的时间复杂度.+?|的空间复杂度.+?|的原理.+?|的作用.+?|怎么实现.*?|是什么.*?)[？?。!\s]*$"
)

_EN_PAIR_IN_Q_RE = re.compile(
    r"(?:between|compare|preferable\s+to|vs\.?|versus)\s+(.+?)\s+(?:and|vs\.?|versus|to)\s+(.+?)(?:\s+in\s+terms|[?.!]|$)",
    re.IGNORECASE,
)
_EN_PREFERABLE_RE = re.compile(
    r"(?:is|are)\s+(?:a\s+|an\s+|the\s+)?([A-Za-z0-9_+.#\-\s]{2,35}?)\s+"
    r"(?:preferable|better|faster|superior)\s+(?:to|than)\s+"
    r"(?:a\s+|an\s+|the\s+)?([A-Za-z0-9_+.#\-\s]{2,35}?)(?:[?.!]|$)",
    re.IGNORECASE,
)
_ZH_PAIR_IN_Q_RE = re.compile(r"([\u4e00-\u9fffA-Za-z0-9_+\-]{2,20})\s*(?:和|与|跟)\s*([\u4e00-\u9fffA-Za-z0-9_+\- ]{2,20}?)(?:有什么|的区别|的异同|对比|比较|[？?。!]|$)")


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def is_followup_question(
    question: str,
    history: tuple[ConversationTurn, ...] = (),
) -> bool:
    """Return True if the question depends on prior conversation context."""
    q = question.strip()
    if not q:
        return False
    if (
        _EN_EXPANSION_RE.match(q)
        or _ZH_EXPANSION_RE.match(q)
        or _EN_CAUSAL_RE.match(q)
        or _ZH_CAUSAL_RE.match(q)
        or _EN_OTHER_RE.match(q)
        or _ZH_OTHER_RE.match(q)
    ):
        return True

    if _has_cjk(q):
        if len(q) <= 32 and _ZH_PRONOUN_RE.search(q):
            return True
        if _ZH_ELLIPTIC_RE.match(q):
            return True
        if history and len(q) <= 18 and _ZH_IMPLICIT_FOLLOWUP_RE.search(q):
            return True
        return False

    words = q.split()
    if len(words) <= 12 and _EN_ELLIPTIC_PREFIX_RE.match(q):
        return True
    if len(words) <= 16 and _EN_PRONOUN_RE.search(q):
        # Ignore standalone questions that only use dummy-"it" (e.g., "When is it better to use a BST?")
        stripped = _EN_DUMMY_IT_RE.sub("", q)
        if _EN_PRONOUN_RE.search(stripped):
            return True
    if history and len(words) <= 10 and _EN_IMPLICIT_FOLLOWUP_RE.search(q):
        return True
    return False


def _strip_article(phrase: str) -> str:
    return re.sub(r"^(?:a|an|the)\s+", "", phrase.strip(), flags=re.IGNORECASE).strip(" ?.!,;:")


def _clean_answer(answer: str) -> str:
    cleaned = _PREFIX_RE.sub("", _CITE_RE.sub("", answer or "")).strip()
    return re.sub(r"\s+", " ", cleaned)


def _leaf_heading(heading_path: str) -> str:
    if not heading_path:
        return ""
    parts = [p.strip() for p in re.split(r"\s*[>»/]\s*", heading_path) if p.strip()]
    # Skip bare filename segments like "DiscreteMath.md"
    for part in reversed(parts):
        if not re.search(r"\.(?:md|txt|pdf)$", part, re.IGNORECASE):
            return part
    return parts[-1] if parts else ""


def _extract_pair_entities(question: str) -> tuple[str, str] | None:
    m = _EN_PREFERABLE_RE.search(question)
    if m:
        return (_strip_article(m.group(1)), _strip_article(m.group(2)))
    m = _EN_PAIR_IN_Q_RE.search(question)
    if m:
        left = _strip_article(m.group(1))
        right = _strip_article(m.group(2))
        if left and right and left.lower() != right.lower():
            return (left, right)
    m = _ZH_PAIR_IN_Q_RE.search(question)
    if m:
        left = m.group(1).strip()
        right = m.group(2).strip()
        if left and right and left != right:
            return (left, right)
    return None


def _extract_primary_subject(turn: ConversationTurn) -> str:
    """Extract the most salient topic/entity from a prior conversation turn."""
    q = turn.question.strip()

    # Check Chinese topic patterns first (e.g., "一致性哈希中虚拟节点有什么作用？" -> "一致性哈希中的虚拟节点")
    if _has_cjk(q):
        m_in = re.search(r"^(.{2,16}?)中(?:的)?(.{2,16}?)(?:有什么|的作用|是什么|如何|怎么|为什么)", q)
        if m_in:
            return f"{m_in.group(1).strip()}中的{m_in.group(2).strip()}"
        m_what = re.search(r"^(?:什么是|请问)?(.{2,24}?)(?:是什么|怎么实现|如何工作|有什么作用|的原理|的时间复杂度|的空间复杂度)", q)
        if m_what:
            cand = m_what.group(1).strip(" ？?，,的是")
            if cand and not _ZH_PRONOUN_RE.search(cand):
                return cand

    # Check English topic patterns
    m_en = re.search(
        r"^(?:how\s+does|how\s+do|what\s+is|what\s+are|when\s+does|when\s+is|why\s+does)\s+"
        r"(?:a\s+|an\s+|the\s+)?(.+?)(?:\s+(?:work|build|assign|detect|exist|handle|use|represent|preferable)|[?.!]|$)",
        q,
        re.IGNORECASE,
    )
    if m_en:
        cand = _strip_article(m_en.group(1))
        if cand and len(cand.split()) <= 7 and not _EN_PRONOUN_RE.fullmatch(cand):
            return cand

    # Prefer leaf heading if available and specific
    leaf = _leaf_heading(turn.heading_path)
    if leaf:
        return leaf

    # Fallback to extracted constraints from question
    q_constraints = extract_constraints(q)
    if q_constraints:
        return q_constraints[0]

    # Last resort: strip question punctuation
    return q.rstrip("?.!？。 ")


def _pick_other_sibling(turn: ConversationTurn, primary_subject: str) -> str | None:
    """Choose a sibling heading that is distinct from the current heading and topic."""
    if not turn.sibling_headings:
        return None
    current_leaf = _leaf_heading(turn.heading_path).lower()
    primary_low = primary_subject.lower()
    q_low = turn.question.lower()

    for sib in turn.sibling_headings:
        s_clean = sib.strip()
        if not s_clean:
            continue
        s_low = s_clean.lower()
        # Skip if sibling matches current heading or is already mentioned in prev question
        if current_leaf and (s_low == current_leaf or s_low in current_leaf or current_leaf in s_low):
            continue
        if primary_low and (s_low in primary_low or primary_low in s_low):
            continue
        # Check first significant token of sibling (e.g., "Kruskal" in "Kruskal's Algorithm")
        first_tok = re.split(r"[\s'’]+", s_low)[0]
        if len(first_tok) >= 3 and first_tok in q_low:
            continue
        return s_clean
    return None


def _extract_other_entity_from_answer(turn: ConversationTurn, primary_subject: str) -> str | None:
    """If sibling_headings is absent, check if the prior answer names a contrasting entity."""
    ans = _clean_answer(turn.answer)
    if not ans:
        return None
    q_low = turn.question.lower()
    prim_low = primary_subject.lower()
    for ent in extract_constraints(ans):
        e_low = ent.lower()
        if e_low not in q_low and e_low not in prim_low and len(ent) >= 3:
            return ent
    return None


def _resolve_followup(query: str, history: tuple[ConversationTurn, ...], lang: DetectedLang) -> str:
    """Resolve a follow-up query into a self-contained standalone query."""
    # Walk back to the most recent substantive turn if the latest was itself a short follow-up
    turn = history[-1]
    if is_followup_question(turn.question) and len(history) >= 2:
        for candidate in reversed(history[:-1]):
            if not is_followup_question(candidate.question):
                # Keep latest sibling_headings / heading_path if present on last turn
                turn = ConversationTurn(
                    question=candidate.question,
                    answer=turn.answer or candidate.answer,
                    heading_path=turn.heading_path or candidate.heading_path,
                    sibling_headings=turn.sibling_headings or candidate.sibling_headings,
                    cited_paths=turn.cited_paths or candidate.cited_paths,
                )
                break

    q = query.strip()
    primary = _extract_primary_subject(turn)
    pair = _extract_pair_entities(turn.question)
    is_zh = lang == "zh" or (_has_cjk(q) and not re.search(r"[A-Za-z]{3,}", q))

    # 1. "And the other one?" / "那另一个呢" -> sibling heading first, then pair, then answer contrast
    if _EN_OTHER_RE.match(q) or _ZH_OTHER_RE.match(q):
        sibling = _pick_other_sibling(turn, primary)
        if sibling:
            if _has_cjk(q):
                return f"{sibling}是什么？它是如何工作的？"
            # Preserve action intent from previous question when possible (e.g. "build an MST")
            m_action = re.search(
                r"^(How\s+does)\s+.+?\s+((?:build|work|find|sort|handle|detect|assign).+?)[?.!]*$",
                turn.question.strip(),
                re.IGNORECASE,
            )
            if m_action:
                return f"How does {sibling} {m_action.group(2)}?"
            return f"How does {sibling} work?"

        if pair:
            first, second = pair
            if _has_cjk(q):
                return f"相比 {first}，{second} 的原理和特点是什么？"
            return f"How does {second} work compared to {first}?"

        other_ent = _extract_other_entity_from_answer(turn, primary)
        if other_ent:
            if _has_cjk(q):
                return f"{other_ent} 是如何工作的？"
            return f"How does {other_ent} work?"

        if _has_cjk(q):
            return f"除了{primary}之外，另一种方法是什么？"
        return f"What is the alternative to {primary}?"

    # 2. Short causal follow-ups: "Why?" / "How?" / "为什么？" / "怎么实现？"
    m_en_causal = _EN_CAUSAL_RE.match(q)
    if m_en_causal:
        word = m_en_causal.group(1).lower()
        core = turn.question.strip().rstrip("?.! ")
        # Strip leading interrogative to build a clean standalone why/how question
        core_body = re.sub(
            r"^(?:how\s+does|how\s+do|what\s+is|what\s+are|when\s+is|when\s+does)\s+",
            "",
            core,
            flags=re.IGNORECASE,
        )
        if word == "why":
            return f"Why does {core_body} work this way, and what problem does it solve?"
        return f"How is {primary} implemented in detail?"

    m_zh_causal = _ZH_CAUSAL_RE.match(q)
    if m_zh_causal:
        zh_word = m_zh_causal.group(1)
        if zh_word in ("为什么", "为啥"):
            return f"{primary}为什么这样设计？背后的原因是什么？"
        return f"{primary}的具体实现原理和步骤是什么？"

    # 3. Short expansion follow-ups: "Tell me more" / "Elaborate" / "展开说说" / "还有呢"
    if _EN_EXPANSION_RE.match(q):
        if pair:
            return f"What are additional details, trade-offs, and use cases for {pair[0]} and {pair[1]}?"
        return f"What are additional details, trade-offs, and key properties of {primary}?"

    if _ZH_EXPANSION_RE.match(q):
        if pair:
            return f"详细说明{pair[0]}和{pair[1]}的更多细节、权衡与适用场景。"
        return f"详细说明{primary}的更多细节、原理与适用场景。"

    # 4. Anaphoric pronoun substitution (former / latter / it / its / 它 / 这个 / 那个)
    if pair:
        first, second = pair
        if re.search(r"\b(?:former|first one)\b", q, re.IGNORECASE):
            return re.sub(r"\b(?:the\s+)?(?:former|first one)\b", first, q, count=1, flags=re.IGNORECASE)
        if re.search(r"\b(?:latter|second one)\b", q, re.IGNORECASE):
            return re.sub(r"\b(?:the\s+)?(?:latter|second one)\b", second, q, count=1, flags=re.IGNORECASE)
        if "前者" in q:
            return q.replace("前者", first, 1)
        if "后者" in q:
            return q.replace("后者", second, 1)

    if _has_cjk(q):
        # Substitute Chinese anaphoric pronouns in-place
        replaced = re.sub(
            r"(?:它们|它|该算法|该方法|这个|那个|这些|那些)",
            primary,
            q,
            count=1,
        )
        if replaced != q:
            return replaced
        if _ZH_ELLIPTIC_RE.match(q):
            inner = q[1:].rstrip("呢？? ").strip()
            return f"{primary}的{inner}是什么？"
        return f"关于{primary}：{q}"

    # English pronoun in-place substitution
    if re.search(r"\bits\b", q, re.IGNORECASE):
        possessive = f"{primary}'" if primary.endswith("s") else f"{primary}'s"
        return re.sub(r"\bits\b", possessive, q, count=1, flags=re.IGNORECASE)
    if re.search(r"\btheir\b", q, re.IGNORECASE):
        possessive = f"{primary}'" if primary.endswith("s") else f"{primary}'s"
        return re.sub(r"\btheir\b", possessive, q, count=1, flags=re.IGNORECASE)
    if re.search(r"\b(?:it|they|them|this|that|these|those)\b", q, re.IGNORECASE):
        return re.sub(
            r"\b(?:it|they|them|this|that|these|those)\b",
            primary,
            q,
            count=1,
            flags=re.IGNORECASE,
        )

    # Elliptic prefix ("What about space complexity?" / "And how does Prim's algorithm differ?")
    if _EN_ELLIPTIC_PREFIX_RE.match(q):
        tail = _EN_ELLIPTIC_PREFIX_RE.sub("", q).strip(" ?.!")
        if is_zh:
            return f"{primary}的{tail}是什么？"
        if re.match(r"^(?:how|what|why|when|where|which|does|do|is|are)\b", tail, re.IGNORECASE):
            cap_tail = tail[0].upper() + tail[1:] if tail else tail
            return f"{cap_tail} compared to {primary}?"
        return f"What is {tail} for {primary}?"

    return f"{q} regarding {primary}"


def _clean_sub_query(sq: str) -> str:
    s = re.sub(r"\s+", " ", sq.strip().strip(",;，；"))
    if not s:
        return ""
    # Capitalize leading ASCII letter for cleanliness
    if s[0].isascii() and s[0].islower():
        s = s[0].upper() + s[1:]
    return s


def _split_multi_question_marks(query: str) -> list[str]:
    """Split strings containing two or more distinct '?'-terminated questions."""
    parts = [p.strip() for p in re.split(r"(?<=[?？])\s+", query.strip()) if p.strip()]
    if len(parts) >= 2:
        return parts
    return []


def _split_enumeration(text: str, *, is_zh: bool) -> list[str]:
    """Split 'A, B, and C' or 'A、B 和 C' into items when 2+ items are present."""
    if is_zh:
        if "、" in text:
            raw_parts = re.split(r"[、,，]\s*|\s*(?:和|与|以及)\s*", text)
            items = [p.strip() for p in raw_parts if p.strip()]
            return items if len(items) >= 2 else []
        return []

    if "," in text:
        raw_parts = re.split(r",\s*(?:and\s+)?|\s+and\s+", text, flags=re.IGNORECASE)
        items = [p.strip() for p in raw_parts if p.strip()]
        if len(items) >= 3:
            return items
    return []


def _contains_atomic_and_pair(text: str) -> bool:
    low = text.lower()
    return any(pair in low for pair in _ATOMIC_AND_PAIRS)


def decompose_query(query: str, *, max_sub_queries: int = 4) -> tuple[str, ...]:
    """Decompose a multi-part query into 1..max_sub_queries standalone sub-queries."""
    q = query.strip()
    if not q:
        return ()

    cap = max(1, min(max_sub_queries, 4))

    # 1. Multiple explicit question marks (e.g. "What is Raft? How does log replication work?")
    multi_q = _split_multi_question_marks(q)
    if len(multi_q) >= 2:
        return tuple(_clean_sub_query(p) for p in multi_q[:cap] if _clean_sub_query(p))

    # 2. Multi-clause split (", and ", "; ", " and explain/how/what/why ", "，以及", "；")
    is_zh = _has_cjk(q)
    clause_re = _ZH_CLAUSE_SPLIT_RE if is_zh else _EN_CLAUSE_SPLIT_RE
    clauses = [c.strip() for c in clause_re.split(q) if c.strip()]
    if len(clauses) >= 2:
        # Avoid splitting if a clause is tiny (< 4 chars EN or < 2 chars ZH)
        min_len = 2 if is_zh else 4
        if all(len(c) >= min_len for c in clauses):
            cleaned = [_clean_sub_query(c) for c in clauses[:cap]]
            cleaned = [c for c in cleaned if c]
            if len(cleaned) >= 2:
                return tuple(cleaned)

    # 3. Enumeration list ("Explain A, B, and C" / "介绍一下红黑树、AVL 树和 B+ 树")
    if is_zh:
        m_zh_list = _ZH_LIST_STEM_RE.match(q)
        if m_zh_list:
            stem, body = m_zh_list.group(1), m_zh_list.group(2)
            items = _split_enumeration(body, is_zh=True)
            if len(items) >= 2:
                return tuple(_clean_sub_query(f"{stem}{it}") for it in items[:cap])
    else:
        m_en_list = _EN_LIST_STEM_RE.match(q)
        if m_en_list:
            stem, body = m_en_list.group(1), m_en_list.group(2)
            items = _split_enumeration(body, is_zh=False)
            if len(items) >= 3:
                return tuple(_clean_sub_query(f"{stem} {it}") for it in items[:cap])

    # 4. Comparison queries ("Compare A vs B" / "Difference between A and B" / "A 和 B 的区别")
    if is_zh:
        m_zh_cmp = _ZH_COMPARE_RE.match(q)
        if m_zh_cmp:
            a, b = m_zh_cmp.group(1).strip(), m_zh_cmp.group(2).strip()
            if a and b and len(a) <= 30 and len(b) <= 30:
                subs = [f"{a}的原理和特点是什么？", f"{b}的原理和特点是什么？", q]
                return tuple(subs[:cap])
    else:
        m_en_cmp = _EN_COMPARE_RE.match(q) or _EN_BARE_VS_RE.match(q)
        if m_en_cmp:
            a = _strip_article(m_en_cmp.group(1))
            b = _strip_article(m_en_cmp.group(2))
            if a and b and len(a.split()) <= 6 and len(b.split()) <= 6 and not _contains_atomic_and_pair(f"{a} and {b}"):
                subs = [
                    _clean_sub_query(f"What is {a} and its key characteristics?"),
                    _clean_sub_query(f"What is {b} and its key characteristics?"),
                    q,
                ]
                return tuple(subs[:cap])

    # 5. Shared-stem "X and Y" (e.g. "What is the time complexity of quicksort and mergesort?")
    if is_zh:
        m_zh_and = _ZH_SHARED_AND_RE.match(q)
        if m_zh_and:
            a, b, tail = m_zh_and.group(1).strip(), m_zh_and.group(2).strip(), m_zh_and.group(3).strip()
            tail_clean = re.sub(r"^分别", "", tail).strip()
            if a and b and tail_clean:
                return tuple(
                    _clean_sub_query(s) for s in (f"{a}{tail_clean}", f"{b}{tail_clean}")
                )
    else:
        if not _contains_atomic_and_pair(q):
            m_en_and = _EN_SHARED_AND_RE.match(q)
            if m_en_and:
                stem, a, b = m_en_and.group(1).strip(), m_en_and.group(2).strip(), m_en_and.group(3).strip()
                # Avoid splitting when stem already asks for a relationship/difference
                if not re.search(r"\b(?:difference|relationship|between|compare|connection)\b", stem, re.IGNORECASE):
                    if a and b and len(a.split()) <= 4 and len(b.split()) <= 4:
                        qmark = "?" if q.endswith("?") else ""
                        return (
                            _clean_sub_query(f"{stem} {a}{qmark}"),
                            _clean_sub_query(f"{stem} {b}{qmark}"),
                        )

    return (q,)


def looks_multipart(query: str) -> bool:
    """Fast check for whether a query decomposes into multiple sub-queries."""
    return len(decompose_query(query)) > 1


class RuleQueryPlannerBackend:
    """Zero-LLM deterministic backend for follow-up resolution and decomposition."""

    def __init__(self, *, max_sub_queries: int = 4) -> None:
        self.max_sub_queries = max(1, min(max_sub_queries, 4))

    def plan(
        self,
        query: str,
        history: tuple[ConversationTurn, ...],
        *,
        detected_lang: DetectedLang,
        is_followup: bool,
        constraints: tuple[str, ...],
    ) -> QueryPlan:
        resolved = _resolve_followup(query, history, detected_lang) if (is_followup and history) else query
        sub_queries = decompose_query(resolved, max_sub_queries=self.max_sub_queries)
        if not sub_queries:
            sub_queries = (resolved,)

        # Merge any constraints introduced by coreference resolution while keeping original first
        merged_constraints = list(constraints)
        seen = {c.lower() for c in merged_constraints}
        if resolved != query:
            for c in extract_constraints(resolved):
                if c.lower() not in seen:
                    seen.add(c.lower())
                    merged_constraints.append(c)

        return QueryPlan(
            original_query=query,
            resolved_query=resolved,
            sub_queries=sub_queries,
            is_followup=is_followup,
            detected_lang=detected_lang,
            constraints=tuple(merged_constraints),
        )
