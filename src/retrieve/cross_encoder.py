"""Configurable multilingual ONNX rerankers (BGE-v2-m3 INT8, Jina-v2, Qwen3-Reranker-0.6B).

Enforces a top-16 candidate window and 512-token passage cap by default, and exposes
a reusable score(query, passages) API so generation/attribution stages (Track E) can
reuse the already-loaded reranker with zero extra model memory.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

import numpy as np

from src.index.hybrid_store import RetrievedCandidate
from src.retrieve.types import RetrievalHit

BGE_RERANKER_V2_M3_INT8 = "BAAI/bge-reranker-v2-m3-int8"
JINA_RERANKER_V2 = "jinaai/jina-reranker-v2-base-multilingual"
QWEN3_RERANKER_0_6B_REPO = "n24q02m/Qwen3-Reranker-0.6B-ONNX"
QWEN3_RERANKER_0_6B_FILE = "onnx/model_yesno_quantized.onnx"

DEFAULT_RERANK_MODEL = BGE_RERANKER_V2_M3_INT8
DEFAULT_MAX_CANDIDATES = 16
DEFAULT_MAX_TOKENS = 512

_RERANKER_ALIASES: dict[str, str] = {
    "bge-reranker-v2-m3-int8": BGE_RERANKER_V2_M3_INT8,
    "bge-v2-m3-int8": BGE_RERANKER_V2_M3_INT8,
    "baai/bge-reranker-v2-m3-int8": BGE_RERANKER_V2_M3_INT8,
    "jina-reranker-v2": JINA_RERANKER_V2,
    "jina-v2": JINA_RERANKER_V2,
    "jinaai/jina-reranker-v2-base-multilingual": JINA_RERANKER_V2,
    "qwen3-reranker-0.6b": QWEN3_RERANKER_0_6B_REPO,
    "qwen/qwen3-reranker-0.6b": QWEN3_RERANKER_0_6B_REPO,
    "n24q02m/qwen3-reranker-0.6b-onnx": QWEN3_RERANKER_0_6B_REPO,
}

_QWEN3_SYSTEM_PROMPT = (
    "Judge whether the Document meets the requirements based on the Query and the Instruct provided. "
    'Note that the answer can only be "yes" or "no".'
)
_QWEN3_INSTRUCT = "Given a web search query, retrieve relevant passages that answer the query"

_WHITESPACE_RE = re.compile(r"\s+")


def resolve_rerank_model(model_name: str) -> str:
    """Resolve friendly model aliases to canonical HuggingFace / fastembed IDs."""
    key = model_name.strip().lower()
    return _RERANKER_ALIASES.get(key, model_name.strip())


def is_qwen3_reranker(model_name: str) -> bool:
    return "qwen3-reranker" in resolve_rerank_model(model_name).lower()


def sigmoid(logit: float) -> float:
    clamped = max(-20.0, min(20.0, float(logit)))
    return 1.0 / (1.0 + math.exp(-clamped))


def truncate_to_max_tokens(text: str, max_tokens: int = DEFAULT_MAX_TOKENS) -> str:
    """Fast, tokenizer-free upper-bound truncation to at most max_tokens tokens.

    Counts whitespace-delimited English words plus individual CJK characters so
    bilingual passages never exceed the 512-token cross-encoder budget.
    """
    if max_tokens <= 0 or not text:
        return ""
    # Quick path for short strings
    if len(text) <= max_tokens:
        return text
    out_chars: list[str] = []
    tokens = 0
    in_word = False
    for ch in text:
        code = ord(ch)
        is_cjk = (0x4E00 <= code <= 0x9FFF) or (0x3400 <= code <= 0x4DBF)
        if is_cjk:
            if in_word:
                in_word = False
            tokens += 1
            if tokens > max_tokens:
                break
            out_chars.append(ch)
        elif ch.isspace():
            in_word = False
            out_chars.append(ch)
        else:
            if not in_word:
                tokens += 1
                if tokens > max_tokens:
                    break
                in_word = True
            out_chars.append(ch)
    return "".join(out_chars).strip()


@lru_cache(maxsize=2)
def _load_cross_encoder(model_name: str, cache_dir: str | None = None):
    import sys

    from fastembed.rerank.cross_encoder import TextCrossEncoder
    kwargs: dict[str, object] = {"model_name": model_name}
    if sys.platform != "darwin":
        kwargs["threads"] = min(4, max(1, os.cpu_count() or 2))
    if cache_dir:
        kwargs["cache_dir"] = cache_dir
    return TextCrossEncoder(**kwargs)  # type: ignore[arg-type]


@lru_cache(maxsize=1)
def _load_qwen3_reranker(
    repo_id: str,
    model_file: str = QWEN3_RERANKER_0_6B_FILE,
    cache_dir: str | None = None,
) -> tuple[Any, Any, list[str]]:
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download
    from tokenizers import Tokenizer

    dl_kwargs: dict[str, Any] = {}
    if cache_dir:
        dl_kwargs["cache_dir"] = cache_dir
    model_path = hf_hub_download(repo_id=repo_id, filename=model_file, **dl_kwargs)
    tokenizer_path = hf_hub_download(repo_id=repo_id, filename="tokenizer.json", **dl_kwargs)
    raw_tok = Tokenizer.from_file(tokenizer_path)
    tokenizer = raw_tok.compile() if hasattr(raw_tok, "compile") else raw_tok

    sess_opts = ort.SessionOptions()
    threads = min(4, max(1, os.cpu_count() or 2))
    sess_opts.intra_op_num_threads = threads
    sess_opts.inter_op_num_threads = 1
    sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    sess_opts.add_session_config_entry("session.intra_op.allow_spinning", "0")

    session = ort.InferenceSession(model_path, sess_options=sess_opts, providers=["CPUExecutionProvider"])
    input_names = [inp.name for inp in session.get_inputs()]
    return session, tokenizer, input_names


class CrossEncoderReranker:
    """Lazy-loaded configurable multilingual ONNX reranker.

    Supports:
    - 'bge-reranker-v2-m3-int8' (BAAI/bge-reranker-v2-m3-int8, fastembed INT8)
    - 'jina-reranker-v2' (jinaai/jina-reranker-v2-base-multilingual, fastembed)
    - 'qwen3-reranker-0.6b' (n24q02m/Qwen3-Reranker-0.6B-ONNX yes/no INT8)
    """

    def __init__(
        self,
        model_name: str = DEFAULT_RERANK_MODEL,
        *,
        cache_dir: str | None = None,
        max_candidates: int = DEFAULT_MAX_CANDIDATES,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        qwen3_model_file: str = QWEN3_RERANKER_0_6B_FILE,
    ) -> None:
        self.model_name = resolve_rerank_model(model_name)
        self.cache_dir = cache_dir
        self.max_candidates = max(1, int(max_candidates))
        self.max_tokens = max(32, int(max_tokens))
        self.qwen3_model_file = qwen3_model_file
        self._model: Any = None

    def _ensure_model(self) -> Any:
        if self._model is None:
            if is_qwen3_reranker(self.model_name):
                self._model = _load_qwen3_reranker(
                    self.model_name, self.qwen3_model_file, self.cache_dir
                )
            else:
                self._model = _load_cross_encoder(self.model_name, self.cache_dir)
        return self._model

    def _score_qwen3(self, query: str, passages: list[str]) -> list[float]:
        session, tokenizer, input_names = self._ensure_model()
        prompts = [
            f"<|im_start|>system\n{_QWEN3_SYSTEM_PROMPT}<|im_end|>\n"
            f"<|im_start|>user\n<Instruct>: {_QWEN3_INSTRUCT}\n"
            f"<Query>: {query}\n<Document>: {p}<|im_end|>\n"
            f"<|im_start|>assistant\n<think>\n\n</think>\n\n"
            for p in passages
        ]
        probs: list[float] = []
        # Score in small batches to keep CPU RAM low
        batch_size = 4
        for start in range(0, len(prompts), batch_size):
            batch = prompts[start : start + batch_size]
            encs = tokenizer.encode_batch(batch)
            truncated = [list(e.ids)[: self.max_tokens] for e in encs]
            max_len = max((len(ids) for ids in truncated), default=1)
            input_ids = np.full((len(batch), max_len), 151643, dtype=np.int64)
            attention_mask = np.zeros((len(batch), max_len), dtype=np.int64)
            for row_i, ids in enumerate(truncated):
                length = len(ids)
                if length > 0:
                    input_ids[row_i, :length] = ids
                    attention_mask[row_i, :length] = 1
            feeds: dict[str, Any] = {}
            if "input_ids" in input_names:
                feeds["input_ids"] = input_ids
            if "attention_mask" in input_names:
                feeds["attention_mask"] = attention_mask
            if "position_ids" in input_names:
                pos = np.maximum(np.cumsum(attention_mask, axis=1) - 1, 0).astype(np.int64)
                feeds["position_ids"] = pos
            out = session.run(None, feeds)[0]
            arr = np.asarray(out, dtype=np.float64)
            # yes/no model outputs shape (B, 2) where [:, 0]=no, [:, 1]=yes (or (B, 1))
            if arr.ndim == 2 and arr.shape[1] == 2:
                for row in arr:
                    probs.append(sigmoid(float(row[1] - row[0])))
            elif arr.ndim == 3 and arr.shape[2] == 2:
                for row_i in range(arr.shape[0]):
                    last_idx = int(attention_mask[row_i].sum()) - 1
                    probs.append(sigmoid(float(arr[row_i, last_idx, 1] - arr[row_i, last_idx, 0])))
            else:
                flat = arr.reshape(arr.shape[0], -1)
                for row in flat:
                    probs.append(sigmoid(float(row[-1])))
        return probs

    def warmup(self) -> float:
        """Preload the ONNX reranker session so the first user query avoids cold-start latency."""
        import time as _time

        t0 = _time.perf_counter()
        self.score("warmup", ["warmup"])
        return round((_time.perf_counter() - t0) * 1000.0, 2)

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        """Return calibrated [0.0, 1.0] relevance probabilities for (query, passage) pairs.

        Reusable directly by Track E for sentence-level attribution without loading
        a second model into memory. Passages are capped at self.max_tokens.
        """
        if not passages:
            return []
        trimmed_query = truncate_to_max_tokens(query, min(128, self.max_tokens // 2))
        passage_budget = max(32, self.max_tokens - 64)
        trimmed = [truncate_to_max_tokens(p, passage_budget) for p in passages]

        if is_qwen3_reranker(self.model_name):
            return self._score_qwen3(trimmed_query, trimmed)

        model = self._ensure_model()
        raw_scores = list(model.rerank(trimmed_query, trimmed))
        return [sigmoid(float(s)) for s in raw_scores]

    def score_pairs(self, query: str, texts: list[str]) -> list[float]:
        """Backward-compatible alias for score(query, texts)."""
        return self.score(query, texts)

    def rerank(
        self,
        query: str,
        hits: list[RetrievalHit],
        *,
        top_k: int | None = None,
    ) -> list[RetrievalHit]:
        """Rerank up to self.max_candidates (default 16) RetrievalHits."""
        if not hits:
            return []
        window = hits[: self.max_candidates]
        passages = [f"{h.heading_path}\n{h.text}" for h in window]
        probs = self.score(query, passages)
        scored: list[RetrievalHit] = []
        for hit, prob in zip(window, probs, strict=True):
            channels = hit.channels if "rerank" in hit.channels else (*hit.channels, "rerank")
            scored.append(
                RetrievalHit(
                    chunk_id=hit.chunk_id,
                    source=hit.source,
                    heading=hit.heading,
                    heading_path=hit.heading_path,
                    text=hit.text,
                    score=float(prob),
                    start_line=hit.start_line,
                    end_line=hit.end_line,
                    channels=channels,
                    file_type=hit.file_type,
                    tags=hit.tags,
                    page=hit.page,
                    rel_path=hit.rel_path,
                )
            )
        scored.sort(key=lambda h: h.score, reverse=True)
        return scored[:top_k] if top_k is not None else scored

    def rerank_candidates(
        self,
        query: str,
        candidates: Sequence[RetrievedCandidate],
        *,
        top_k: int | None = None,
    ) -> list[RetrievedCandidate]:
        """Rerank up to self.max_candidates (default 16) RetrievedCandidates."""
        if not candidates:
            return []
        window = list(candidates[: self.max_candidates])
        passages = [f"{c.chunk.heading_path}\n{c.chunk.text}" for c in window]
        probs = self.score(query, passages)
        rescored: list[RetrievedCandidate] = []
        for cand, prob in zip(window, probs, strict=True):
            channels = cand.channels if "rerank" in cand.channels else (*cand.channels, "rerank")
            rescored.append(
                RetrievedCandidate(
                    chunk=cand.chunk,
                    score=float(prob),
                    channels=channels,
                    dense_score=cand.dense_score,
                    bm25_score=cand.bm25_score,
                    sparse_score=cand.sparse_score,
                    rank=cand.rank,
                )
            )
        rescored.sort(key=lambda c: c.score, reverse=True)
        trimmed = rescored[:top_k] if top_k is not None else rescored
        return [
            RetrievedCandidate(
                chunk=c.chunk,
                score=c.score,
                channels=c.channels,
                dense_score=c.dense_score,
                bm25_score=c.bm25_score,
                sparse_score=c.sparse_score,
                rank=i,
            )
            for i, c in enumerate(trimmed, start=1)
        ]


def create_reranker(
    model_name: str = DEFAULT_RERANK_MODEL,
    *,
    cache_dir: str | None = None,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> CrossEncoderReranker:
    """Create a configured CrossEncoderReranker from a model name or alias."""
    return CrossEncoderReranker(
        model_name=model_name,
        cache_dir=cache_dir,
        max_candidates=max_candidates,
        max_tokens=max_tokens,
    )
