"""100% local, zero-API-key grounded extractive synthesizer with inline citations."""

from __future__ import annotations

import re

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
})


def _extract_question_and_blocks(messages: list[dict[str, str]]) -> tuple[str, list[tuple[int, str, str]], str]:
    user_content = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            user_content = m.get("content", "")
            break

    q_match = _QUESTION_HEADING_RE.search(user_content) or _QUESTION_INLINE_RE.search(user_content)
    question = q_match.group(1).strip() if q_match else user_content.strip()
    lang = "zh" if any("\u4e00" <= ch <= "\u9fff" for ch in question) else "en"

    blocks: list[tuple[int, str, str]] = []
    for match in _BLOCK_RE.finditer(user_content):
        idx = int(match.group(1))
        header = match.group(2).strip()
        body = match.group(3).strip()
        if body:
            blocks.append((idx, header, body))
    return question, blocks, lang


def _clean_sentence(s: str) -> str:
    s = re.sub(r"^#+\s*", "", s.strip())
    s = re.sub(r"^[-*]\s+", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _content_tokens(text: str) -> set[str]:
    return {
        t
        for t in tokenize(text)
        if (t not in _EN_STOPWORDS and len(t) >= 2) or any("\u4e00" <= c <= "\u9fff" for c in t)
    }


class LocalExtractiveLLM:
    """Deterministic local synthesizer that grounds every sentence in retrieved chunks.

    Requires no API keys, no network, and no external LLM server. Explicitly abstains
    when retrieved passages do not contain sufficient evidence for the question.
    """

    def __init__(self, *, max_sentences: int = 3, min_overlap: float = 0.16) -> None:
        self.max_sentences = max_sentences
        self.min_overlap = min_overlap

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

        if not blocks:
            return (
                "知识库中未找到足够依据回答该问题。"
                if lang == "zh"
                else "I don't have enough information in the knowledge base to answer this question."
            )

        q_tokens = _content_tokens(question)
        if not q_tokens:
            q_tokens = set(tokenize(question))

        scored_sentences: list[tuple[float, float, int, str]] = []
        for rank, (src_idx, header, body) in enumerate(blocks):
            header_toks = _content_tokens(header)
            header_overlap = len(q_tokens & header_toks) / max(1, len(q_tokens))
            rank_bonus = 0.10 / (rank + 1)

            for raw_sent in _SENTENCE_SPLIT_RE.split(body):
                sent = _clean_sentence(raw_sent)
                if len(sent) < 20 or sent.startswith("```"):
                    continue
                s_toks = _content_tokens(sent)
                if not s_toks:
                    continue
                sent_overlap = len(q_tokens & s_toks) / max(1, len(q_tokens))
                evidence_overlap = max(sent_overlap, 0.5 * (sent_overlap + header_overlap))
                if evidence_overlap < self.min_overlap:
                    continue
                score = evidence_overlap + rank_bonus
                scored_sentences.append((score, evidence_overlap, src_idx, sent))

        scored_sentences.sort(key=lambda item: item[0], reverse=True)
        if not scored_sentences:
            return (
                "知识库中未找到足够依据回答该问题。"
                if lang == "zh"
                else "I don't have enough information in the knowledge base to answer this question."
            )

        chosen: list[str] = []
        seen_text: set[str] = set()
        for score, _ev, src_idx, sent in scored_sentences:
            if score < self.min_overlap and chosen:
                break
            norm = sent.lower()
            if norm in seen_text:
                continue
            seen_text.add(norm)
            ending = "" if sent.endswith((".", "!", "?", "。", "！", "？")) else "."
            chosen.append(f"{sent}{ending} [{src_idx}]")
            if len(chosen) >= self.max_sentences:
                break

        return " ".join(chosen)
