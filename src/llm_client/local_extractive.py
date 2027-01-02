"""100% local, zero-API-key grounded extractive synthesizer with calibrated abstention and cross-lingual support."""

from __future__ import annotations

import re

import numpy as np

from src.augment.sanitize import clean_line
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.embeddings.protocol import EmbeddingProvider
from src.retrieve.tokenize import tokenize

_BLOCK_RE = re.compile(r'\[(\d+)\]\s*(.+?)\n"""\n([\s\S]*?)\n"""')
_QUESTION_HEADING_RE = re.compile(r"##\s*(?:Question|问题)\s*\n([\s\S]+?)\Z")
_QUESTION_INLINE_RE = re.compile(
    r"(?:Question|问题)[:：]\s*(.+?)(?:\n\n|\n(?:Retrieved context|Context|参考资料)[:：]?|\Z)",
    re.S,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])\s*")
_MD_HEADING_RE = re.compile(r"^\s*#{1,6}\s+")
_METADATA_LINE_RE = re.compile(
    r"^\s*(?:tags|title|date|author|source|category|updated|created|aliases|slug|status)\s*[:：]",
    re.IGNORECASE,
)
_HR_OR_TABLE_SEP_RE = re.compile(r"^\s*(?:[-*_]{3,}|\|?[\s:-]+\|[\s|:-]*)\s*$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+•▪◦‣]\s+|\(?\d+[.)]\s+)")
_DANGLING_END_RE = re.compile(
    r"\b(?:by|of|with|to|in|for|from|at|on|and|or|the|a|an|that|which|as|into|about|is|are|was|were|be|have|has|using|via)\s*[.!?]?\s*$",
    re.IGNORECASE,
)
_CJK_DANGLING_END_RE = re.compile(r"(?:的|了|和|与|在|对|把|被|将|为|于|以|及|或|由)\s*[。！？]?\s*$")

_EN_STOPWORDS = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "to", "of", "in", "on", "at", "for", "with", "by", "from", "as",
    "and", "or", "not", "this", "that", "it", "its", "what", "how", "why",
    "when", "where", "which", "who", "does", "do", "did", "can", "could",
    "should", "would", "about", "into", "between", "under", "over", "use",
    "using", "used", "have", "has", "had", "more", "most", "some", "any",
    "than", "then", "also", "such", "make", "need", "there", "their", "they",
    "you", "your", "our", "we", "explain", "describe", "tell", "give",
    "four", "three", "two", "one", "main", "key", "best", "list", "work",
    "works", "working", "differ", "difference", "differences", "compare",
    "vs", "versus", "rule", "rules", "handle", "handles",
    "prevent", "prevents", "avoid", "avoids", "ensure", "ensures",
    "assumption", "profile", "recipe", "final", "won", "necessary",
    "conditions", "feature", "features", "step", "steps", "way", "ways",
    "process", "system", "systems", "model", "models", "data", "code",
    "method", "methods", "approach", "technique", "algorithm", "algorithms",
    "design", "pattern", "patterns", "issue", "issues", "problem", "problems",
    "concept", "overview", "summary", "notes", "note", "example", "examples",
    "memory", "time", "fast", "slow", "high", "low", "new", "old",
    "multiple", "single", "distributed", "network", "networks", "server",
    "servers", "client", "clients", "node", "nodes", "file", "files",
    "user", "users", "state", "type", "types", "value", "values",
})

_ZH_STOPWORDS = frozenset({
    "的", "了", "是", "在", "有", "和", "与", "为", "中", "到", "对", "从", "以",
    "及", "或", "也", "都", "就", "而", "被", "把", "让", "给", "等", "个", "这",
    "那", "哪", "几", "什", "么", "怎", "吗", "呢", "吧", "啊", "可", "能", "会",
    "要", "不", "没", "很", "更", "最", "一", "二", "三", "四", "五", "六", "七",
    "八", "九", "十", "些", "种", "下", "上", "里", "内", "外", "前", "后", "间",
    "时", "用", "使", "作", "做", "问", "答", "请", "说", "讲", "看", "来", "去",
    "什么", "为什", "为什么", "怎么", "如何", "哪些", "多少", "可以", "是否",
    "没有", "有哪", "哪几", "几个", "四个", "三个", "两个", "一个", "这个", "那个",
    "以及", "或者", "通过", "使用", "进行", "具有", "包括", "主要", "常见", "基本",
    "方面", "区别", "介绍", "说明", "一下", "不会", "不能", "操作", "原理", "机制",
    "特点", "作用", "工作", "实现", "方法", "问题", "现象", "保护", "分配", "分别",
    "需要", "要求", "存在", "防止", "避免", "提高", "降低", "影响", "解决", "处理",
    "支持", "提供", "保证", "控制", "管理", "设计", "结构", "模式", "系统", "数据",
})


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _is_cjk_char(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef"


def _extract_question_and_blocks(messages: list[dict[str, str]]) -> tuple[str, list[tuple[int, str, str]], str]:
    user_content = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            user_content = m.get("content", "")
            break

    q_match = _QUESTION_HEADING_RE.search(user_content) or _QUESTION_INLINE_RE.search(user_content)
    question = q_match.group(1).strip() if q_match else user_content.strip()
    lang = "zh" if _has_cjk(question) else "en"

    blocks: list[tuple[int, str, str]] = []
    for match in _BLOCK_RE.finditer(user_content):
        idx = int(match.group(1))
        header = match.group(2).strip()
        body = match.group(3).strip()
        if body:
            blocks.append((idx, header, body))
    return question, blocks, lang


def _is_heading_or_title_line(raw_line: str, header: str) -> bool:
    s = raw_line.strip()
    if not s:
        return True
    if _MD_HEADING_RE.match(s) or _METADATA_LINE_RE.match(s) or _HR_OR_TABLE_SEP_RE.match(s):
        return True
    if s.startswith("---") and s.endswith("---"):
        return True
    # Check if cleaned line matches the chunk heading or looks like a standalone title without punctuation
    cleaned = clean_line(s)
    if not cleaned:
        return True
    if cleaned.lower() in header.lower() and len(cleaned) <= 80 and not cleaned.endswith((".", "!", "?", "。", "！", "？")):
        return True
    # Short title-like line without terminal sentence punctuation and without a predicate/clause
    if not cleaned.endswith((".", "!", "?", "。", "！", "？")):
        if _has_cjk(cleaned):
            if len(cleaned) <= 22 and "，" not in cleaned and "、" not in cleaned and "：" not in cleaned and "是" not in cleaned:
                return True
        else:
            words = cleaned.split()
            if len(words) <= 7 and "," not in cleaned and ":" not in cleaned:
                # Title Case or lecture header like "Raft summary (copied from lecture)"
                cap_ratio = sum(1 for w in words if w[:1].isupper()) / max(1, len(words))
                if cap_ratio >= 0.55 or "(" in cleaned and ")" in cleaned:
                    return True
    return False


def _extract_prose_paragraphs(body: str, header: str) -> list[str]:
    """Extract clean prose paragraphs from a chunk body, skipping headings, code fences, and metadata,
    and rejoining hard-wrapped lines before sentence splitting."""
    paragraphs: list[str] = []
    buf: list[str] = []
    in_fence = False

    def _flush() -> None:
        if not buf:
            return
        merged = buf[0]
        for nxt in buf[1:]:
            if merged.endswith("-") and len(merged) >= 2 and merged[-2].isalpha() and nxt and nxt[0].islower():
                merged = merged[:-1] + nxt
            elif merged and nxt and (_is_cjk_char(merged[-1]) or _is_cjk_char(nxt[0])):
                merged = merged + nxt
            else:
                merged = merged + " " + nxt
        if merged.strip():
            paragraphs.append(merged.strip())
        buf.clear()

    for raw_line in body.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("\x60\x60\x60"):
            _flush()
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if not stripped:
            _flush()
            continue
        if _is_heading_or_title_line(raw_line, header):
            _flush()
            continue
        cleaned = clean_line(raw_line)
        if not cleaned:
            _flush()
            continue
        if _LIST_ITEM_RE.match(raw_line):
            _flush()
            buf.append(cleaned)
            continue
        buf.append(cleaned)

    _flush()
    return paragraphs


def _is_sentence_fragment(sent: str) -> bool:
    s = sent.strip()
    if not s:
        return True
    if _has_cjk(s):
        if len(s) < 12:
            return True
        if _CJK_DANGLING_END_RE.search(s):
            return True
        return False
    if len(s) < 24 or len(s.split()) < 4:
        return True
    if _DANGLING_END_RE.search(s):
        return True
    return False


def _content_tokens(text: str) -> set[str]:
    out: set[str] = set()
    for t in tokenize(text):
        if _has_cjk(t):
            if t in _ZH_STOPWORDS or len(t) == 1:
                continue
            out.add(t)
        else:
            if t not in _EN_STOPWORDS and len(t) >= 2:
                out.add(t)
    return out


def _stem_ascii(tok: str) -> str:
    if len(tok) >= 5 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) >= 4 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def _ascii_terms(text: str) -> set[str]:
    out: set[str] = set()
    for t in re.findall(r"[a-z0-9]+", text.lower()):
        if len(t) < 2 or t.isdigit() or t in _EN_STOPWORDS:
            continue
        stemmed = _stem_ascii(t)
        if stemmed not in _EN_STOPWORDS:
            out.add(stemmed)
    return out


def _abstain_message(lang: str) -> str:
    if lang == "zh":
        return "知识库中未找到足够依据回答该问题。"
    return "I don't have enough information in the knowledge base to answer this question."


def _cross_lingual_prefix(question_lang: str, answer_is_cjk: bool) -> str:
    if question_lang == "en" and answer_is_cjk:
        return "(From Chinese notes) "
    if question_lang == "zh" and not answer_is_cjk:
        return "（摘自英文笔记）"
    return ""


class LocalExtractiveLLM:
    """Deterministic local synthesizer that grounds every sentence in retrieved chunks.

    Requires no API keys, no network, and no external LLM server. When given a neural
    EmbeddingProvider, combines passage-level and sentence-level semantic relevance with
    key-term grounding for calibrated abstention and cross-lingual (EN <-> ZH) support.
    """

    def __init__(
        self,
        *,
        max_sentences: int = 3,
        min_overlap: float = 0.16,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self.max_sentences = max_sentences
        self.min_overlap = min_overlap
        self.embedding_provider = embedding_provider
        self.last_evidence_strength: str = "none"

    def _has_semantic_provider(self) -> bool:
        return self.embedding_provider is not None and not isinstance(
            self.embedding_provider, HashEmbeddingProvider
        )

    def generate(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_sec: float | None = None,
    ) -> str:
        del model, temperature, max_tokens, timeout_sec
        question, blocks, lang = _extract_question_and_blocks(messages)
        self.last_evidence_strength = "none"

        if not blocks:
            return _abstain_message(lang)

        q_tokens = _content_tokens(question)
        if not q_tokens:
            q_tokens = {t for t in tokenize(question) if t not in _EN_STOPWORDS and t not in _ZH_STOPWORDS}
        q_ascii = _ascii_terms(question)
        q_is_cjk = _has_cjk(question)

        # Build clean prose paragraphs per block and extract complete, non-heading sentences
        block_clean_texts: list[str] = []
        block_tokens: list[set[str]] = []
        block_ascii: list[set[str]] = []
        # (block_idx, rank, src_idx, header, sent)
        candidates: list[tuple[int, int, int, str, str]] = []

        for rank, (src_idx, header, body) in enumerate(blocks):
            paras = _extract_prose_paragraphs(body, header)
            clean_block = " ".join(paras)
            block_clean_texts.append(clean_block[:1200] if clean_block else clean_line(header))
            full_block_for_lex = f"{header} {clean_block}"
            block_tokens.append(_content_tokens(full_block_for_lex))
            block_ascii.append(_ascii_terms(full_block_for_lex))

            per_block_count = 0
            for para in paras:
                for raw_sent in _SENTENCE_SPLIT_RE.split(para):
                    sent = raw_sent.strip()
                    if _is_sentence_fragment(sent):
                        continue
                    candidates.append((rank, rank, src_idx, header, sent))
                    per_block_count += 1
                    if per_block_count >= 12 or len(candidates) >= 56:
                        break
                if per_block_count >= 12 or len(candidates) >= 56:
                    break
            if len(candidates) >= 56:
                break

        if not candidates:
            return _abstain_message(lang)

        use_semantic = self._has_semantic_provider()
        sent_sims: list[float] = [0.0] * len(candidates)
        passage_sims: list[float] = [0.0] * len(blocks)
        sent_vecs: np.ndarray | None = None

        if use_semantic and self.embedding_provider is not None:
            texts = [question] + block_clean_texts + [c[4] for c in candidates]
            vecs = self.embedding_provider.embed(texts)
            q_vec = vecs[0]
            n_blocks = len(block_clean_texts)
            p_vecs = vecs[1 : 1 + n_blocks]
            s_vecs = vecs[1 + n_blocks :]
            passage_sims = [float(x) for x in (p_vecs @ q_vec)]
            sent_sims = [float(x) for x in (s_vecs @ q_vec)]
            sent_vecs = s_vecs

        # (total_score, rel, cand_idx, src_idx, sent, sent_is_cjk, p_sim)
        scored: list[tuple[float, float, int, int, str, bool, float]] = []

        for i, (b_idx, rank, src_idx, header, sent) in enumerate(candidates):
            s_toks = _content_tokens(sent)
            b_toks = block_tokens[b_idx]
            h_toks = _content_tokens(header)
            s_ascii = _ascii_terms(sent)
            b_ascii = block_ascii[b_idx]
            sent_is_cjk = _has_cjk(sent)

            sent_overlap = len(q_tokens & s_toks) / max(1, len(q_tokens)) if q_tokens else 0.0
            block_overlap = len(q_tokens & b_toks) / max(1, len(q_tokens)) if q_tokens else 0.0
            header_overlap = len(q_tokens & h_toks) / max(1, len(q_tokens)) if q_tokens else 0.0
            ascii_cov_block = len(q_ascii & b_ascii) / len(q_ascii) if q_ascii else 0.0
            ascii_cov_sent = len(q_ascii & s_ascii) / len(q_ascii) if q_ascii else 0.0

            # Meaningful retrieval rank prior so top-ranked passages beat incidental matches in [4]/[5]
            rank_bonus = 0.11 / (rank + 1)

            if use_semantic:
                s_sim = sent_sims[i]
                p_sim = passage_sims[b_idx]
                cross_lingual = q_is_cjk != sent_is_cjk

                if cross_lingual:
                    # If a Chinese query explicitly names ASCII technical entities (e.g. Kubernetes, GPU, SwiftUI, Zig),
                    # require those entities to be grounded in the English passage.
                    min_zh_ascii_cov = 0.67 if len(q_ascii) >= 2 else 0.50
                    if q_is_cjk and q_ascii and ascii_cov_block < min_zh_ascii_cov and s_sim < 0.78:
                        continue
                    shared_ascii = bool(q_ascii & b_ascii)
                    if q_is_cjk:
                        ascii_bonus = 0.16 * ascii_cov_block if (q_ascii and ascii_cov_block >= min_zh_ascii_cov) else 0.0
                        has_strong_ascii = bool(q_ascii) and ascii_cov_block >= min_zh_ascii_cov and s_sim >= 0.38 and p_sim >= 0.36
                    else:
                        # English query -> Chinese passage: any shared technical ASCII term (e.g. MySQL, Git, DAG) is strong evidence
                        ascii_bonus = 0.12 if shared_ascii else 0.0
                        has_strong_ascii = shared_ascii and s_sim >= 0.46 and p_sim >= 0.44
                    rel = max(0.55 * s_sim + 0.35 * p_sim, 0.72 * s_sim + 0.18 * p_sim) + 0.10 * sent_overlap + ascii_bonus

                    # Calibrated cross-lingual abstention gate (handles multi-topic chunks with high sentence sim)
                    has_strong_sem = (s_sim >= 0.54 and p_sim >= 0.48) or (s_sim >= 0.58 and p_sim >= 0.38)
                    if not (has_strong_ascii or has_strong_sem):
                        continue
                else:
                    # Same-language grounding
                    if not q_is_cjk:
                        # English -> English: require genuine lexical/entity grounding alongside semantic similarity
                        if q_ascii and ascii_cov_block < 0.34 and s_sim < 0.70:
                            continue
                        # If query has multiple technical ASCII terms, matching only 1 generic term is insufficient
                        if len(q_ascii) >= 3 and ascii_cov_block < 0.40 and s_sim < 0.68:
                            continue
                        ascii_bonus = 0.14 * (0.6 * ascii_cov_sent + 0.4 * ascii_cov_block) if q_ascii else 0.0
                        rel = 0.42 * s_sim + 0.28 * p_sim + 0.20 * sent_overlap + 0.10 * block_overlap + ascii_bonus
                        if s_sim < 0.38 or p_sim < 0.36:
                            continue
                        if block_overlap < 0.25 and ascii_cov_block < 0.34 and s_sim < 0.64:
                            continue
                        if rel < 0.47:
                            continue
                    else:
                        # Chinese -> Chinese: if query specifies ASCII entities, require them to be grounded
                        min_zh_ascii_cov = 0.67 if len(q_ascii) >= 2 else 0.50
                        if q_ascii and ascii_cov_block < min_zh_ascii_cov and s_sim < 0.74:
                            continue
                        ascii_bonus = 0.15 * ascii_cov_block if (q_ascii and ascii_cov_block >= 0.5) else 0.0
                        rel = 0.45 * s_sim + 0.25 * p_sim + 0.20 * sent_overlap + 0.10 * block_overlap + ascii_bonus
                        if s_sim < 0.42 or p_sim < 0.38:
                            continue
                        if block_overlap < 0.20 and sent_overlap < 0.15 and ascii_cov_block < 0.5 and s_sim < 0.66:
                            continue
                        if rel < 0.48:
                            continue

                scored.append((rel + rank_bonus, rel, i, src_idx, sent, sent_is_cjk, p_sim))
            else:
                if not s_toks:
                    continue
                if sent_overlap < self.min_overlap:
                    continue
                evidence_overlap = max(sent_overlap, 0.7 * sent_overlap + 0.3 * header_overlap)
                scored.append((evidence_overlap + rank_bonus, evidence_overlap, i, src_idx, sent, sent_is_cjk, evidence_overlap))

        if not scored:
            return _abstain_message(lang)

        scored.sort(key=lambda item: item[0], reverse=True)

        # Language preference (F13): if strong evidence exists in the question's own language, prefer it
        overall_best_score = scored[0][0]
        same_lang_scored = [item for item in scored if item[5] == q_is_cjk]
        if same_lang_scored and same_lang_scored[0][0] >= 0.86 * overall_best_score:
            active_pool = same_lang_scored
        else:
            active_pool = scored

        best_score, best_rel, best_cand_idx, best_src_idx, _best_sent, best_is_cjk, _best_psim = active_pool[0]

        # Calibrate evidence strength honestly; low evidence abstains in semantic mode
        if use_semantic:
            if best_rel >= 0.58:
                self.last_evidence_strength = "high"
            elif best_rel >= 0.47:
                self.last_evidence_strength = "medium"
            else:
                self.last_evidence_strength = "none"
                return _abstain_message(lang)
        else:
            if best_rel >= 0.45:
                self.last_evidence_strength = "high"
            elif best_rel >= 0.25:
                self.last_evidence_strength = "medium"
            else:
                self.last_evidence_strength = "low"

        chosen: list[str] = []
        chosen_tok_sets: list[set[str]] = []
        chosen_cand_indices: list[int] = []
        seen_norm: set[str] = set()

        for _score, rel, cand_idx, src_idx, sent, sent_is_cjk, p_sim in active_pool:
            if chosen:
                # Keep answer language consistent with the primary selected sentence
                if sent_is_cjk != best_is_cjk:
                    continue
                if src_idx == best_src_idx:
                    if rel < max(0.44 if use_semantic else self.min_overlap, 0.80 * best_rel):
                        continue
                else:
                    # Strict bar before pulling from a second chunk to prevent topic mixing
                    if rel < max(0.52 if use_semantic else 0.30, 0.90 * best_rel):
                        continue
                    if use_semantic and p_sim < 0.48:
                        continue

            norm = re.sub(r"\s+", " ", sent.lower()).strip()
            if norm in seen_norm:
                continue

            # Near-duplicate filtering (token Jaccard + semantic cosine)
            s_toks = _content_tokens(sent)
            is_near_dup = False
            for prev_toks in chosen_tok_sets:
                if s_toks and prev_toks:
                    jacc = len(s_toks & prev_toks) / len(s_toks | prev_toks)
                    if jacc >= 0.55:
                        is_near_dup = True
                        break
            if not is_near_dup and sent_vecs is not None:
                cur_vec = sent_vecs[cand_idx]
                for prev_idx in chosen_cand_indices:
                    if float(cur_vec @ sent_vecs[prev_idx]) >= 0.82:
                        is_near_dup = True
                        break
            if is_near_dup:
                continue

            seen_norm.add(norm)
            chosen_tok_sets.append(s_toks)
            chosen_cand_indices.append(cand_idx)
            ending = "" if sent.endswith((".", "!", "?", "。", "！", "？")) else ("。" if sent_is_cjk else ".")
            chosen.append(f"{sent}{ending} [{src_idx}]")
            if len(chosen) >= self.max_sentences:
                break

        if not chosen:
            self.last_evidence_strength = "none"
            return _abstain_message(lang)

        prefix = _cross_lingual_prefix(lang, best_is_cjk)
        return prefix + " ".join(chosen)
