"""100% local, zero-API-key grounded answer synthesizer backed by a multilingual cross-encoder."""

from __future__ import annotations

import re

from src.augment.sanitize import clean_line
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.embeddings.protocol import EmbeddingProvider
from src.generation.text_utils import (
    clean_latex_and_code,
    is_mid_word_start,
    strip_pdf_subheading_prefix,
)
from src.ingest.pdf_loader import is_pdf_heading_line
from src.retrieve.cross_encoder import DEFAULT_RERANK_MODEL, CrossEncoderReranker
from src.retrieve.tokenize import tokenize

# Calibrated on the dev split of eval/natural_eval_dataset.json (never tuned on test)
DEFAULT_ABSTAIN_THRESHOLD = 0.25
HIGH_EVIDENCE_THRESHOLD = 0.65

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
_LEADING_CONNECTOR_RE = re.compile(
    r"^(?:(?:however|moreover|furthermore|therefore|thus|additionally|also|similarly|consequently|instead|meanwhile|nonetheless|nevertheless|in addition|on the other hand|as a result|for example|for instance)\s*[,，]\s*|because\s+|(?:然而|但是|不过|此外|另外|因此|所以|同时|例如)[，,：:\s]*)",
    re.IGNORECASE,
)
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
    "four", "three", "two", "one", "main", "key", "best", "list",
})

_ZH_STOPWORDS = frozenset({
    "的", "了", "是", "在", "有", "和", "与", "为", "中", "到", "对", "从", "以",
    "及", "或", "也", "都", "就", "而", "被", "把", "让", "给", "等", "个", "这",
    "那", "哪", "几", "什", "么", "怎", "吗", "呢", "吧", "啊", "可", "能", "会",
    "要", "不", "没", "很", "更", "最", "一", "二", "三", "四", "五", "六", "七",
    "八", "九", "十", "些", "种", "下", "上", "里", "内", "外", "前", "后", "间",
    "什么", "为什", "为什么", "怎么", "如何", "哪些", "多少", "可以", "是否",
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
    if not s or is_mid_word_start(s):
        return True
    if _MD_HEADING_RE.match(s) or _METADATA_LINE_RE.match(s) or _HR_OR_TABLE_SEP_RE.match(s):
        return True
    if s.startswith("---") and s.endswith("---"):
        return True
    if is_pdf_heading_line(s):
        return True
    cleaned = clean_line(s)
    if not cleaned:
        return True
    if cleaned.lower() in header.lower() and len(cleaned) <= 85 and not cleaned.endswith((".", "!", "?", "。", "！", "？")):
        return True
    # Bare bilingual title like "鸽巢原理 (The Pigeonhole Principle)" with no predicate
    if not cleaned.endswith((".", "!", "?", "。", "！", "？")):
        if _has_cjk(cleaned):
            if len(cleaned) <= 32 and "，" not in cleaned and "、" not in cleaned and "：" not in cleaned and "是" not in cleaned and "用" not in cleaned:
                return True
        else:
            words = cleaned.split()
            if len(words) <= 7 and "," not in cleaned and ":" not in cleaned:
                cap_ratio = sum(1 for w in words if w[:1].isupper()) / max(1, len(words))
                if cap_ratio >= 0.55 or ("(" in cleaned and ")" in cleaned):
                    return True
    return False


def _extract_prose_paragraphs(body: str, header: str) -> list[str]:
    """Extract clean prose paragraphs from a chunk body, skipping headings, PDF titles, code fences, and metadata."""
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
        if len(s) < 10:
            return True
        if _CJK_DANGLING_END_RE.search(s):
            return True
        return False
    if len(s) < 20 or len(s.split()) < 4:
        return True
    if _DANGLING_END_RE.search(s):
        return True
    return False


def _strip_leading_connector(text: str) -> str:
    """Remove leading discourse connectors such as 'However,' or '此外，' from an answer span."""
    stripped = _LEADING_CONNECTOR_RE.sub("", text.strip(), count=1).strip()
    if not stripped:
        return text.strip()
    if stripped[0].islower():
        stripped = stripped[0].upper() + stripped[1:]
    return stripped


def _extract_sentences(body: str, header: str) -> list[str]:
    """Extract ordered, clean sentences from a chunk body."""
    sents: list[str] = []
    for para in _extract_prose_paragraphs(body, header):
        for raw_sent in _SENTENCE_SPLIT_RE.split(para):
            s = strip_pdf_subheading_prefix(clean_latex_and_code(raw_sent.strip()), heading_path=header)
            if not _is_sentence_fragment(s):
                sents.append(s)
    return sents


def _build_contiguous_windows(sents: list[str], *, max_windows: int = 8) -> list[tuple[str, int]]:
    """Build contiguous 1- and 2-sentence windows from ordered sentences.

    Returns list of (window_text, num_sentences). Never emits a lone colon-ending stub.
    """
    windows: list[tuple[str, int]] = []
    seen: set[str] = set()
    n = len(sents)
    # 2-sentence contiguous windows first (richer, complete context)
    for i in range(n - 1):
        s1 = sents[i].rstrip()
        s2 = sents[i + 1].rstrip()
        if s2.endswith((":", "：")):
            continue
        sep = "" if (_has_cjk(s1[-1:]) and _has_cjk(s2[:1])) else " "
        win = f"{s1}{sep}{s2}"
        if len(win) <= 720 and win not in seen:
            seen.add(win)
            windows.append((win, 2))
            if len(windows) >= max_windows:
                return windows
    # 1-sentence windows (skip colon-ending lead-ins and bare table headers)
    for s in sents:
        st = s.rstrip()
        if st.endswith((":", "：")):
            continue
        if " — " in st and len(st) < 90 and not any(ch in st for ch in ("O(", "Θ(", "Ω(", ".", "。")) and st.startswith(("操作", "Feature", "Algorithm", "Operation", "Method", "Property")):
            continue
        if st not in seen:
            seen.add(st)
            windows.append((st, 1))
            if len(windows) >= max_windows:
                break
    return windows


def _content_tokens(text: str) -> set[str]:
    out: set[str] = set()
    for t in tokenize(text):
        if _has_cjk(t):
            if t not in _ZH_STOPWORDS and len(t) > 1:
                out.add(t)
        else:
            if t not in _EN_STOPWORDS and len(t) >= 2:
                out.add(t)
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


def _finalize_span(span: str, src_idx: int) -> str:
    clean = _strip_leading_connector(span).rstrip()
    clean = clean.rstrip(":：").rstrip()
    is_cjk = _has_cjk(clean)
    ending = "" if clean.endswith((".", "!", "?", "。", "！", "？")) else ("。" if is_cjk else ".")
    return f"{clean}{ending} [{src_idx}]"


class LocalExtractiveLLM:
    """Deterministic local synthesizer backed by a multilingual cross-encoder reranker.

    Requires no API keys and no external LLM server. When given a neural EmbeddingProvider
    or a CrossEncoderReranker, scores passages and contiguous sentence windows with a
    multilingual cross-encoder and decides abstention + evidence strength from ONE
    calibrated threshold.
    """

    def __init__(
        self,
        *,
        max_sentences: int = 3,
        min_overlap: float = 0.16,
        embedding_provider: EmbeddingProvider | None = None,
        reranker: CrossEncoderReranker | None = None,
        abstain_threshold: float = DEFAULT_ABSTAIN_THRESHOLD,
        high_threshold: float = HIGH_EVIDENCE_THRESHOLD,
    ) -> None:
        self.max_sentences = max_sentences
        self.min_overlap = min_overlap
        self.embedding_provider = embedding_provider
        self._reranker = reranker
        self.abstain_threshold = abstain_threshold
        self.high_threshold = high_threshold
        self.last_evidence_strength: str = "none"
        self.last_best_score: float = 0.0
        self.last_passage_scores: dict[int, float] = {}

    def _get_reranker(self) -> CrossEncoderReranker | None:
        if self._reranker is not None:
            return self._reranker
        if self.embedding_provider is not None and not isinstance(
            self.embedding_provider, HashEmbeddingProvider
        ):
            self._reranker = CrossEncoderReranker(model_name=DEFAULT_RERANK_MODEL)
            return self._reranker
        return None

    def _generate_lexical(
        self,
        question: str,
        blocks: list[tuple[int, str, str]],
        lang: str,
    ) -> str:
        """Lightweight lexical fallback used when no neural provider/reranker is configured (e.g. hash unit tests)."""
        q_tokens = _content_tokens(question)
        if not q_tokens:
            q_tokens = {t for t in tokenize(question) if t not in _EN_STOPWORDS and t not in _ZH_STOPWORDS}
        q_is_cjk = _has_cjk(question)

        scored: list[tuple[float, float, int, str, bool]] = []
        for rank, (src_idx, header, body) in enumerate(blocks):
            sents = _extract_sentences(body, header)
            h_toks = _content_tokens(header)
            rank_bonus = 0.08 / (rank + 1)
            best_block_ov = 0.0
            for sent in sents:
                if sent.rstrip().endswith((":", "：")):
                    continue
                s_toks = _content_tokens(sent)
                if not s_toks:
                    continue
                ov = len(q_tokens & s_toks) / max(1, len(q_tokens)) if q_tokens else 0.0
                h_ov = len(q_tokens & h_toks) / max(1, len(q_tokens)) if q_tokens else 0.0
                best_block_ov = max(best_block_ov, ov)
                if ov < self.min_overlap:
                    continue
                rel = max(ov, 0.7 * ov + 0.3 * h_ov)
                scored.append((rel + rank_bonus, rel, src_idx, sent, _has_cjk(sent)))
            self.last_passage_scores[src_idx] = best_block_ov

        if not scored:
            return _abstain_message(lang)

        scored.sort(key=lambda item: item[0], reverse=True)
        same_lang = [item for item in scored if item[4] == q_is_cjk]
        pool = same_lang if (same_lang and same_lang[0][0] >= 0.85 * scored[0][0]) else scored

        _, best_rel, best_src, _, best_is_cjk = pool[0]
        self.last_best_score = best_rel
        if best_rel >= 0.45:
            self.last_evidence_strength = "high"
        elif best_rel >= 0.25:
            self.last_evidence_strength = "medium"
        else:
            self.last_evidence_strength = "low"

        chosen: list[str] = []
        chosen_tok_sets: list[set[str]] = []
        for _, rel, src_idx, sent, is_cjk in pool:
            if chosen:
                if is_cjk != best_is_cjk:
                    continue
                if src_idx == best_src and rel < max(self.min_overlap, 0.80 * best_rel):
                    continue
                if src_idx != best_src and rel < max(0.30, 0.90 * best_rel):
                    continue
            s_toks = _content_tokens(sent)
            if any(
                s_toks and pt and (len(s_toks & pt) / len(s_toks | pt)) >= 0.55
                for pt in chosen_tok_sets
            ):
                continue
            chosen_tok_sets.append(s_toks)
            chosen.append(_finalize_span(sent, src_idx))
            if len(chosen) >= self.max_sentences:
                break

        if not chosen:
            self.last_evidence_strength = "none"
            return _abstain_message(lang)
        return _cross_lingual_prefix(lang, best_is_cjk) + " ".join(chosen)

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
        self.last_best_score = 0.0
        self.last_passage_scores = {}

        if not blocks:
            return _abstain_message(lang)

        reranker = self._get_reranker()
        if reranker is None:
            return self._generate_lexical(question, blocks, lang)

        # Stage 1: Score every retrieved passage with the multilingual cross-encoder
        passage_texts: list[str] = []
        block_sents: list[list[str]] = []
        for _src_idx, header, body in blocks:
            sents = _extract_sentences(body, header)
            block_sents.append(sents)
            clean_body = " ".join(sents) if sents else clean_line(body)
            passage_texts.append(f"{header}\n{clean_body[:500]}")

        passage_probs = reranker.score_pairs(question, passage_texts)
        for (src_idx, _h, _b), prob in zip(blocks, passage_probs, strict=True):
            self.last_passage_scores[src_idx] = prob

        ranked_block_indices = sorted(
            range(len(blocks)),
            key=lambda i: passage_probs[i],
            reverse=True,
        )
        top_p_idx = ranked_block_indices[0]
        top_p_prob = passage_probs[top_p_idx]

        # Fast abstention if even the best passage is far below threshold
        if top_p_prob < self.abstain_threshold * 0.6:
            self.last_best_score = top_p_prob
            self.last_evidence_strength = "none"
            return _abstain_message(lang)

        # Stage 2: Build contiguous sentence windows from the top 2 passages and score with cross-encoder
        top_blocks = [i for i in ranked_block_indices[:2] if passage_probs[i] >= max(0.08, 0.45 * top_p_prob)]
        # (block_i, src_idx, header, win_text, n_sents, p_prob)
        window_items: list[tuple[int, int, str, str, int, float]] = []
        for b_i in top_blocks:
            src_idx, header, _body = blocks[b_i]
            sents = block_sents[b_i]
            if not sents:
                continue
            max_w = 6 if b_i == top_p_idx else 3
            for win_text, n_sents in _build_contiguous_windows(sents, max_windows=max_w):
                window_items.append((b_i, src_idx, header, win_text, n_sents, passage_probs[b_i]))

        if not window_items:
            self.last_best_score = top_p_prob
            self.last_evidence_strength = "none"
            return _abstain_message(lang)

        win_probs = reranker.score_pairs(question, [f"{w[2]}\n{w[3]}" for w in window_items])

        # Combine passage & window cross-encoder probability; gently prefer complete 2-sentence windows
        # (combined_score, raw_prob, src_idx, win_text, n_sents, is_cjk, p_prob)
        scored_windows: list[tuple[float, float, int, str, int, bool, float]] = []
        for (_b_i, src_idx, _hdr, win_text, n_sents, p_prob), w_prob in zip(window_items, win_probs, strict=True):
            # True calibrated relevance is anchored by both passage and window cross-encoder probabilities
            cal_prob = 0.35 * p_prob + 0.65 * w_prob
            # Prefer concise, directly relevant spans without unconditionally boosting 2-sentence windows
            rank_score = cal_prob
            scored_windows.append((rank_score, cal_prob, src_idx, win_text, n_sents, _has_cjk(win_text), p_prob))

        scored_windows.sort(key=lambda x: x[0], reverse=True)

        # Prefer same-language window when strong same-language evidence exists
        q_is_cjk = _has_cjk(question)
        best_rank_score = scored_windows[0][0]
        same_lang = [w for w in scored_windows if w[5] == q_is_cjk and w[1] >= self.abstain_threshold]
        if same_lang and same_lang[0][0] >= 0.85 * best_rank_score:
            chosen_win = same_lang[0]
        else:
            chosen_win = scored_windows[0]

        _rscore, best_cal_prob, best_src_idx, best_text, _nsents, best_is_cjk, best_p_prob = chosen_win
        # Update best passage score to reflect the chosen window's calibrated score
        effective_score = max(best_cal_prob, min(best_p_prob, best_cal_prob + 0.08))
        self.last_best_score = effective_score

        # Stage 3: Single calibrated abstention decision
        if effective_score < self.abstain_threshold:
            self.last_evidence_strength = "none"
            return _abstain_message(lang)

        # Calibrated evidence strength consistent with source relevance labels
        self.last_passage_scores[best_src_idx] = effective_score
        if effective_score >= self.high_threshold:
            self.last_evidence_strength = "high"
        else:
            self.last_evidence_strength = "medium"

        prefix = _cross_lingual_prefix(lang, best_is_cjk)
        return prefix + _finalize_span(best_text, best_src_idx)
