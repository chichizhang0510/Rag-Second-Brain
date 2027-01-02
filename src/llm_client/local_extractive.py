"""100% local, zero-API-key grounded extractive synthesizer with cross-lingual support."""

from __future__ import annotations

import re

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
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。！？])\s+|\n+")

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
    "时", "用", "使", "作", "做", "问", "答", "请", "说", "讲", "看", "来", "去",
    "什么", "为什", "为什么", "怎么", "如何", "哪些", "多少", "可以", "是否",
    "没有", "有哪", "哪几", "几个", "四个", "三个", "两个", "一个", "这个", "那个",
    "以及", "或者", "通过", "使用", "进行", "具有", "包括", "主要", "常见", "基本",
    "方面", "区别", "介绍", "说明", "一下", "不会", "不能", "操作",
})


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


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


def _clean_sentence(s: str) -> str:
    return clean_line(s)


def _content_tokens(text: str) -> set[str]:
    out: set[str] = set()
    for t in tokenize(text):
        if _has_cjk(t):
            if t in _ZH_STOPWORDS:
                continue
            # Prefer 2-char CJK bigrams over single characters unless single char is non-stopword
            if len(t) == 1 and t in _ZH_STOPWORDS:
                continue
            out.add(t)
        else:
            if t not in _EN_STOPWORDS and len(t) >= 2:
                out.add(t)
    return out


def _ascii_terms(text: str) -> set[str]:
    return {
        t
        for t in re.findall(r"[a-z0-9]+", text.lower())
        if len(t) >= 2 and t not in _EN_STOPWORDS
    }


def _abstain_message(lang: str) -> str:
    if lang == "zh":
        return "知识库中未找到足够依据回答该问题。"
    return "I don't have enough information in the knowledge base to answer this question."


class LocalExtractiveLLM:
    """Deterministic local synthesizer that grounds every sentence in retrieved chunks.

    Requires no API keys, no network, and no external LLM server. When given a neural
    EmbeddingProvider, supports cross-lingual (EN <-> ZH) sentence selection and
    calibrated abstention so unrelated passages are never mixed into answers.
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

        # Collect clean candidate sentences across retrieved blocks
        candidates: list[tuple[int, int, str, str]] = []  # (rank, src_idx, header, sent)
        for rank, (src_idx, header, body) in enumerate(blocks):
            in_fence = False
            for raw_line in body.splitlines():
                if raw_line.strip().startswith("```"):
                    in_fence = not in_fence
                    continue
                if in_fence:
                    continue
                for raw_sent in _SENTENCE_SPLIT_RE.split(raw_line):
                    sent = _clean_sentence(raw_sent)
                    min_len = 10 if _has_cjk(sent) else 20
                    if len(sent) < min_len:
                        continue
                    candidates.append((rank, src_idx, header, sent))
                    if len(candidates) >= 48:
                        break
                if len(candidates) >= 48:
                    break
            if len(candidates) >= 48:
                break

        if not candidates:
            return _abstain_message(lang)

        use_semantic = self._has_semantic_provider()
        sem_sims: list[float] = [0.0] * len(candidates)
        if use_semantic and self.embedding_provider is not None:
            texts = [question] + [sent for _, _, _, sent in candidates]
            vecs = self.embedding_provider.embed(texts)
            q_vec = vecs[0]
            sent_vecs = vecs[1:]
            sims = sent_vecs @ q_vec
            sem_sims = [float(s) for s in sims]

        scored_sentences: list[tuple[float, float, int, str]] = []  # (score, rel, src_idx, sent)
        for i, (rank, src_idx, header, sent) in enumerate(candidates):
            s_toks = _content_tokens(sent)
            header_toks = _content_tokens(header)
            s_ascii = _ascii_terms(sent)
            sent_overlap = len(q_tokens & s_toks) / max(1, len(q_tokens)) if q_tokens else 0.0
            header_overlap = len(q_tokens & header_toks) / max(1, len(q_tokens)) if q_tokens else 0.0
            ascii_bonus = 0.22 if (q_ascii and (q_ascii & s_ascii)) else 0.0
            rank_bonus = 0.05 / (rank + 1)

            if use_semantic:
                sem = sem_sims[i]
                cross_lingual = q_is_cjk != _has_cjk(sent)
                if cross_lingual:
                    rel = max(sem, 0.85 * sem + 0.35 * sent_overlap) + ascii_bonus
                    if sem < 0.32 and not (sem >= 0.22 and ascii_bonus > 0):
                        continue
                else:
                    # Require genuine semantic or direct sentence lexical match (not header-only)
                    rel = 0.65 * sem + 0.45 * sent_overlap + 0.10 * header_overlap + ascii_bonus
                    if sem < 0.34 and sent_overlap < 0.22:
                        continue
                    if sem < 0.20:
                        continue
                scored_sentences.append((rel + rank_bonus, rel, src_idx, sent))
            else:
                if not s_toks:
                    continue
                # Lexical-only fallback: require direct sentence overlap so unrelated sentences never sneak in
                if sent_overlap < self.min_overlap:
                    continue
                evidence_overlap = max(sent_overlap, 0.7 * sent_overlap + 0.3 * header_overlap)
                scored_sentences.append((evidence_overlap + rank_bonus, evidence_overlap, src_idx, sent))

        scored_sentences.sort(key=lambda item: item[0], reverse=True)
        if not scored_sentences:
            return _abstain_message(lang)

        best_score, best_rel, best_src_idx, _ = scored_sentences[0]

        # Calibrate evidence strength honestly
        if use_semantic:
            if best_rel >= 0.56:
                self.last_evidence_strength = "high"
            elif best_rel >= 0.40:
                self.last_evidence_strength = "medium"
            else:
                self.last_evidence_strength = "low"
        else:
            if best_rel >= 0.45:
                self.last_evidence_strength = "high"
            elif best_rel >= 0.25:
                self.last_evidence_strength = "medium"
            else:
                self.last_evidence_strength = "low"

        chosen: list[str] = []
        seen_text: set[str] = set()
        for _score, rel, src_idx, sent in scored_sentences:
            if chosen:
                if src_idx == best_src_idx:
                    if rel < max(0.32 if use_semantic else self.min_overlap, 0.76 * best_rel):
                        continue
                else:
                    # Stricter bar before pulling sentences from another chunk to prevent topic mixing
                    if rel < max(0.42 if use_semantic else 0.28, 0.88 * best_rel):
                        continue
            norm = sent.lower()
            if norm in seen_text:
                continue
            seen_text.add(norm)
            ending = "" if sent.endswith((".", "!", "?", "。", "！", "？")) else "."
            chosen.append(f"{sent}{ending} [{src_idx}]")
            if len(chosen) >= self.max_sentences:
                break

        return " ".join(chosen)
