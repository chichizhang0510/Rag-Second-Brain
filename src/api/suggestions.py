"""Generate and pipeline-verify natural-language suggested questions for any corpus."""

from __future__ import annotations

import json
import re
from pathlib import Path

from src.augment.builder import build_augmented
from src.augment.citations import verify_citations
from src.augment.types import AugmentOptions
from src.config.settings import RagSettings
from src.embeddings.protocol import EmbeddingProvider
from src.index.corpus import ChunkIndex
from src.llm_client.local_extractive import LocalExtractiveLLM
from src.retrieve.pipeline import retrieve_from_index
from src.retrieve.types import RetrievalConfig

_DATE_OR_NUM_HEADING_RE = re.compile(
    r"^(?:\d{2,4}[./-]\d{1,2}(?:[./-]\d{1,2})?|\d+(?:\.\d+)*\.?|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{2,4})$",
    re.IGNORECASE,
)

_GENERIC_HEADINGS = frozenset({
    "overview", "summary", "introduction", "intro", "notes", "note", "example",
    "examples", "todo", "review", "index", "readme", "misc", "general",
    "practice", "homework", "budget", "details", "background", "conclusion",
    "references", "appendix", "table of contents", "contents", "preamble",
    "running time analysis", "time complexity", "space complexity",
    "analysis", "implementation", "code", "solution", "problem", "exercise",
    "概述", "简介", "总结", "目录", "备注", "示例", "例子", "参考", "练习", "代码", "实现",
})

_IMPERATIVE_PREFIXES = (
    "improve ", "fix ", "add ", "update ", "remove ", "check ", "try ",
    "use ", "make ", "do ", "note ", "see ", "read ", "run ", "build ",
)

_QUESTION_STARTERS_EN = ("what ", "how ", "why ", "when ", "where ", "which ", "who ", "does ", "do ", "is ", "are ", "can ")
_QUESTION_STARTERS_ZH = ("什么", "如何", "为什么", "怎么", "怎样", "哪些", "何时", "是否")

_CACHE_VERSION = 2


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _cjk_ratio(text: str) -> float:
    non_ws = [ch for ch in text if not ch.isspace()]
    if not non_ws:
        return 0.0
    cjk = sum(1 for ch in non_ws if "\u4e00" <= ch <= "\u9fff")
    return cjk / len(non_ws)


def _clean_heading_for_chip(raw_heading: str) -> str:
    s = raw_heading.strip().strip("*_#" + chr(96) + " ").strip()
    s = re.sub(r"^\d{2,4}[./-]\d{1,2}(?:[./-]\d{1,2})?\s+", "", s).strip()
    s = re.sub(r"^\d+(?:\.\d+)*\.?\s+", "", s).strip()
    s = re.sub(r"\s*\(part\s+\d+/\d+\)$", "", s, flags=re.IGNORECASE).strip()
    # Keep only the leaf segment if a heading path like "Doc > Section" was stored
    if " > " in s:
        s = s.split(" > ")[-1].strip()
    s = s.rstrip(":：").strip()
    return s


def _is_good_chip_heading(heading: str) -> bool:
    if not heading or heading.startswith("<") or heading.endswith(">"):
        return False
    stripped = heading.rstrip("?？").strip()
    low = stripped.lower()
    if not low or low in _GENERIC_HEADINGS or _DATE_OR_NUM_HEADING_RE.match(low):
        return False
    if low.startswith(("page ", "part ", "section ", "chapter ", "figure ", "table ")):
        return False
    if low.startswith(_IMPERATIVE_PREFIXES):
        return False
    if len(stripped) < 4 or len(stripped) > 48:
        return False
    if not _has_cjk(stripped) and len(stripped.split()) == 1 and len(stripped) < 6 and not stripped.isupper():
        return False
    return True


def _formulate_natural_question(heading: str, chunk_text: str) -> tuple[str, str]:
    """Turn a section heading + body into a natural-language question in the corpus language.

    Returns (label, query) where both are genuine questions ending in '?' or '？'.
    """
    raw = heading.strip()
    topic = raw.rstrip("?？").strip()
    low = topic.lower()
    chunk_is_zh = _has_cjk(topic) or _cjk_ratio(chunk_text) >= 0.25

    # Already a natural question in the heading
    if raw.endswith(("?", "？")) or low.startswith(_QUESTION_STARTERS_EN) or topic.startswith(_QUESTION_STARTERS_ZH):
        q = topic + ("？" if chunk_is_zh else "?")
        lbl = q if len(q) <= (28 if chunk_is_zh else 48) else q[: (26 if chunk_is_zh else 46)].rstrip() + "…?"
        return lbl, q

    if chunk_is_zh:
        if any(k in topic for k in ("vs", "VS", "对比", "区别", "比较")):
            q = f"{topic}有什么区别？"
        elif any(k in topic for k in ("条件", "性质", "特点", "规则", "优点", "缺点", "步骤")):
            q = f"{topic}有哪些？"
        elif any(k in topic for k in ("原理", "机制", "流程", "过程", "算法")):
            q = f"{topic}是如何工作的？"
        else:
            q = f"什么是{topic}？"
        lbl = q if len(q) <= 26 else q[:24].rstrip() + "…？"
        return lbl, q

    # English natural question formulation
    vs_match = re.match(r"^(.+?)\s+(?:vs\.?|versus)\s+(.+)$", topic, re.IGNORECASE)
    if vs_match:
        a, b = vs_match.group(1).strip(), vs_match.group(2).strip()
        q = f"What is the difference between {a} and {b}?"
    elif any(w in low.split() for w in ("rules", "guidelines", "conventions", "steps", "properties", "conditions", "principles")):
        q = f"What are the {low}?"
    elif any(w in low.split() for w in ("naming", "policy", "standard", "format", "strategy")):
        q = f"What is the {low} convention?" if "naming" in low.split() else f"What is the {low}?"
    elif any(w in low.split() for w in ("process", "workflow", "pipeline", "protocol", "election", "handshake", "replication")):
        q = f"How does the {low} work?"
    elif re.search(r"\b(?:is|are|refers to|means|defined as)\b", chunk_text[:300], re.IGNORECASE):
        q = f"What is {topic}?"
    else:
        q = f"How does {topic} work?"

    lbl = q if len(q) <= 48 else q[:46].rstrip() + "…?"
    return lbl, q


def _headings_match(expected_heading: str, cited_heading: str) -> bool:
    a = _clean_heading_for_chip(expected_heading).lower()
    b = _clean_heading_for_chip(cited_heading).lower()
    if not a or not b:
        return False
    return a == b or a in b or b in a


def _cache_file(index_dir: Path) -> Path:
    return index_dir / "suggestions_cache.json"


def load_cached_suggestions(index_dir: Path, cache_key: str) -> list[dict[str, str]] | None:
    path = _cache_file(index_dir)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if (
            isinstance(payload, dict)
            and payload.get("version") == _CACHE_VERSION
            and payload.get("cache_key") == cache_key
            and isinstance(payload.get("suggestions"), list)
        ):
            return [
                {"label": str(item["label"]), "query": str(item["query"])}
                for item in payload["suggestions"]
                if isinstance(item, dict) and "label" in item and "query" in item
            ]
    except Exception:
        return None
    return None


def save_cached_suggestions(index_dir: Path, cache_key: str, suggestions: list[dict[str, str]]) -> None:
    path = _cache_file(index_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "version": _CACHE_VERSION,
                    "cache_key": cache_key,
                    "suggestions": suggestions,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass


def generate_verified_corpus_suggestions(
    index: ChunkIndex,
    embedding_provider: EmbeddingProvider,
    settings: RagSettings,
    *,
    limit: int = 3,
) -> list[dict[str, str]]:
    """Derive natural-language questions from content and verify each against the real answer pipeline.

    Only keeps questions that produce a grounded, non-abstained answer whose cited source
    matches the candidate's own source file and section.
    """
    if len(index) == 0:
        return []

    seen_topics: set[str] = set()
    by_doc: dict[str, list[tuple[str, str, str, str]]] = {}
    for chunk in index.chunks:
        text = chunk.text.strip()
        min_len = 35 if _has_cjk(text) else 80
        if len(text) < min_len:
            continue
        heading = _clean_heading_for_chip(chunk.heading or "")
        if not _is_good_chip_heading(heading):
            continue
        low = heading.lower()
        if low in seen_topics:
            continue
        seen_topics.add(low)
        lbl, q = _formulate_natural_question(heading, text)
        by_doc.setdefault(chunk.rel_path, []).append((lbl, q, chunk.rel_path, chunk.heading or heading))

    # Round-robin across documents for topical diversity
    candidates: list[tuple[str, str, str, str]] = []
    doc_lists = list(by_doc.values())
    idx = 0
    max_candidates = limit * 4
    while len(candidates) < max_candidates:
        added_any = False
        for items in doc_lists:
            if idx < len(items):
                candidates.append(items[idx])
                added_any = True
                if len(candidates) >= max_candidates:
                    break
        if not added_any:
            break
        idx += 1

    verified: list[dict[str, str]] = []
    llm = LocalExtractiveLLM(embedding_provider=embedding_provider)
    for lbl, q, expected_rel_path, expected_heading in candidates:
        hits = retrieve_from_index(
            q,
            index,
            RetrievalConfig(top_k=5, mode="hybrid"),
            embedding_provider=embedding_provider,
        )
        if not hits:
            continue
        lang = "zh" if _has_cjk(q) else "en"
        messages, cits = build_augmented(hits, q, AugmentOptions(language=lang))
        ans = llm.generate(messages)
        ver = verify_citations(ans, num_sources=len(cits))
        if ver.is_abstention or not ver.valid_indices:
            continue
        # Require that at least one cited source matches the chip's own file & section
        source_matched = False
        for c_idx in ver.valid_indices:
            if 1 <= c_idx <= len(hits):
                cited_hit = hits[c_idx - 1]
                if cited_hit.rel_path == expected_rel_path and _headings_match(expected_heading, cited_hit.heading):
                    source_matched = True
                    break
        if not source_matched:
            continue
        verified.append({"label": lbl, "query": q})
        if len(verified) >= limit:
            break

    return verified


def generate_verified_store_suggestions(
    pipeline: object,
    store: object,
    *,
    limit: int = 3,
) -> list[dict[str, str]]:
    """Derive natural-language questions from SQLiteHybridIndexStore and verify via RagPipeline."""
    from src.index.hybrid_store import SQLiteHybridIndexStore
    from src.pipeline import RagPipeline

    if not isinstance(store, SQLiteHybridIndexStore) or not isinstance(pipeline, RagPipeline):
        return []
    records = store.list_chunks(limit=400)
    if not records:
        return []

    seen_topics: set[str] = set()
    by_doc: dict[str, list[tuple[str, str, str, str]]] = {}
    for rec in records:
        text = rec.text.strip()
        min_len = 35 if _has_cjk(text) else 80
        if len(text) < min_len:
            continue
        heading = _clean_heading_for_chip(rec.heading_path or "")
        if not _is_good_chip_heading(heading):
            continue
        low = heading.lower()
        if low in seen_topics:
            continue
        seen_topics.add(low)
        lbl, q = _formulate_natural_question(heading, text)
        by_doc.setdefault(rec.rel_path, []).append((lbl, q, rec.rel_path, rec.heading_path or heading))

    candidates: list[tuple[str, str, str, str]] = []
    doc_lists = list(by_doc.values())
    idx = 0
    max_candidates = limit * 4
    while len(candidates) < max_candidates:
        added_any = False
        for items in doc_lists:
            if idx < len(items):
                candidates.append(items[idx])
                added_any = True
                if len(candidates) >= max_candidates:
                    break
        if not added_any:
            break
        idx += 1

    verified: list[dict[str, str]] = []
    for lbl, q, expected_rel_path, _expected_heading in candidates:
        try:
            res = pipeline.query(q, top_k=5, llm_backend="local")
        except Exception:
            continue
        if res.grounded.abstained or not res.grounded.citations:
            continue
        cited_paths = {str(c.get("rel_path", "")) for c in res.grounded.citations}
        if expected_rel_path not in cited_paths:
            continue
        verified.append({"label": lbl, "query": q})
        if len(verified) >= limit:
            break

    return verified
