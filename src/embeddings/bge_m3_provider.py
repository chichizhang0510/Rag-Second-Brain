"""BGE-M3 ONNX INT8 provider emitting both dense (1024d) and sparse lexical embeddings.

Runs purely on ONNX Runtime + HuggingFace tokenizers (no PyTorch required),
works on CPU Linux and Apple Silicon, and supports up to 8192-token context.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Any

import numpy as np
from numpy.typing import NDArray

DEFAULT_BGE_M3_REPO = "gpahal/bge-m3-onnx-int8"
DEFAULT_BGE_M3_FILE = "model_quantized.onnx"
_BGE_M3_NATIVE_DIM = 1024
_BGE_M3_MAX_CONTEXT = 8192
_SPECIAL_TOKEN_IDS = frozenset({0, 1, 2, 3})  # XLM-RoBERTa <s>, <pad>, </s>, <unk>


def _l2_normalize(matrix: NDArray[np.float64]) -> NDArray[np.float64]:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms = np.maximum(norms, 1e-12)
    return matrix / norms


def _resolve_bge_m3_repo(model_name: str) -> tuple[str, str]:
    lowered = model_name.strip().lower()
    if lowered in {
        "bge-m3",
        "bge_m3",
        "baai/bge-m3",
        "bge-m3-int8",
        "gpahal/bge-m3-onnx-int8",
    }:
        return DEFAULT_BGE_M3_REPO, DEFAULT_BGE_M3_FILE
    if lowered == "onnx-community/bge-m3-onnx":
        return "onnx-community/bge-m3-ONNX", "onnx/model_int8.onnx"
    return model_name, DEFAULT_BGE_M3_FILE


@lru_cache(maxsize=2)
def _load_bge_m3_session(
    repo_id: str,
    model_file: str,
    cache_dir: str | None = None,
) -> tuple[Any, Any, set[str]]:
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

    providers = ["CPUExecutionProvider"]
    session = ort.InferenceSession(model_path, sess_options=sess_opts, providers=providers)
    output_names = {out.name for out in session.get_outputs()}
    return session, tokenizer, output_names


def _extract_sparse_weights(
    input_ids: NDArray[np.int64],
    attention_mask: NDArray[np.int64],
    sparse_vecs: NDArray[np.floating[Any]],
    *,
    top_k_tokens: int = 128,
) -> list[dict[int, float]]:
    """Aggregate per-position ReLU lexical weights into {token_id: max_weight} maps."""
    results: list[dict[int, float]] = []
    # sparse_vecs has shape (B, T, 1) or (B, T)
    weights = sparse_vecs.squeeze(-1) if sparse_vecs.ndim == 3 else sparse_vecs
    batch_size = input_ids.shape[0]
    for i in range(batch_size):
        token_weights: dict[int, float] = {}
        ids_row = input_ids[i]
        mask_row = attention_mask[i]
        w_row = weights[i]
        for j in range(ids_row.shape[0]):
            if mask_row[j] == 0:
                continue
            tok_id = int(ids_row[j])
            if tok_id in _SPECIAL_TOKEN_IDS:
                continue
            w = float(w_row[j])
            if w <= 0.0:
                continue
            prev = token_weights.get(tok_id)
            if prev is None or w > prev:
                token_weights[tok_id] = w
        if top_k_tokens > 0 and len(token_weights) > top_k_tokens:
            top_items = sorted(token_weights.items(), key=lambda kv: kv[1], reverse=True)[:top_k_tokens]
            token_weights = dict(top_items)
        results.append(token_weights)
    return results


def sparse_dot_product(q_weights: dict[int, float], d_weights: dict[int, float]) -> float:
    """Compute inner product between two BGE-M3 sparse lexical weight dictionaries."""
    if not q_weights or not d_weights:
        return 0.0
    if len(q_weights) > len(d_weights):
        q_weights, d_weights = d_weights, q_weights
    total = 0.0
    for tok_id, w in q_weights.items():
        dw = d_weights.get(tok_id)
        if dw is not None:
            total += w * dw
    return total


class BGEM3EmbeddingProvider:
    """Lazy-loaded BGE-M3 ONNX INT8 provider supporting dense + sparse retrieval.

    Supports up to 8192-token context (no 128-token truncation) and emits both
    L2-normalized 1024-d dense vectors and BGE-M3 learned lexical sparse weights.
    """

    def __init__(
        self,
        model_name: str = DEFAULT_BGE_M3_REPO,
        *,
        output_dim: int | None = None,
        max_length: int = 8192,
        batch_size: int = 8,
        cache_dir: str | None = None,
        sparse_top_k: int = 128,
    ) -> None:
        if output_dim is not None and (output_dim < 32 or output_dim > _BGE_M3_NATIVE_DIM):
            raise ValueError(f"output_dim must be between 32 and {_BGE_M3_NATIVE_DIM}, got {output_dim}")
        if max_length < 16 or max_length > _BGE_M3_MAX_CONTEXT:
            raise ValueError(f"max_length must be between 16 and {_BGE_M3_MAX_CONTEXT}, got {max_length}")
        repo_id, model_file = _resolve_bge_m3_repo(model_name)
        self.model_name = repo_id
        self.model_file = model_file
        self.output_dim = output_dim
        self.max_length = max_length
        self.batch_size = max(1, batch_size)
        self.cache_dir = cache_dir
        self.sparse_top_k = sparse_top_k
        self._session: Any = None
        self._tokenizer: Any = None
        self._output_names: set[str] = set()

    def _ensure_model(self) -> tuple[Any, Any, set[str]]:
        if self._session is None:
            self._session, self._tokenizer, self._output_names = _load_bge_m3_session(
                self.model_name, self.model_file, self.cache_dir
            )
        return self._session, self._tokenizer, self._output_names

    @property
    def dim(self) -> int:
        if self.output_dim is not None:
            return min(self.output_dim, _BGE_M3_NATIVE_DIM)
        return _BGE_M3_NATIVE_DIM

    @property
    def supports_sparse(self) -> bool:
        if self._session is not None:
            return "sparse_vecs" in self._output_names
        return self.model_name == DEFAULT_BGE_M3_REPO

    def _tokenize_batch(self, tokenizer: Any, batch: list[str]) -> tuple[NDArray[np.int64], NDArray[np.int64]]:
        encodings = tokenizer.encode_batch(batch)
        truncated = [list(enc.ids)[: self.max_length] for enc in encodings]
        max_len = max((len(ids) for ids in truncated), default=1)
        input_ids = np.full((len(batch), max_len), 1, dtype=np.int64)
        attention_mask = np.zeros((len(batch), max_len), dtype=np.int64)
        for i, ids in enumerate(truncated):
            length = len(ids)
            if length > 0:
                input_ids[i, :length] = ids
                attention_mask[i, :length] = 1
        return input_ids, attention_mask

    def _run_batch(
        self, batch: list[str], *, want_sparse: bool
    ) -> tuple[NDArray[np.float64], list[dict[int, float]]]:
        session, tokenizer, output_names = self._ensure_model()
        input_ids, attention_mask = self._tokenize_batch(tokenizer, batch)
        feeds = {"input_ids": input_ids, "attention_mask": attention_mask}

        has_dense_name = "dense_vecs" in output_names
        has_sparse_name = "sparse_vecs" in output_names
        requested: list[str] = []
        if has_dense_name:
            requested.append("dense_vecs")
        else:
            requested.append(session.get_outputs()[0].name)
        if want_sparse and has_sparse_name:
            requested.append("sparse_vecs")

        outputs = session.run(requested, feeds)
        raw_dense = np.asarray(outputs[0], dtype=np.float64)
        if raw_dense.ndim == 3:
            # Fallback if a model outputs last_hidden_state (CLS pooling)
            raw_dense = raw_dense[:, 0, :]
        if self.output_dim is not None and raw_dense.shape[1] > self.output_dim:
            raw_dense = raw_dense[:, : self.output_dim]
        dense = _l2_normalize(raw_dense)

        if want_sparse and has_sparse_name and len(outputs) > 1:
            sparse = _extract_sparse_weights(
                input_ids,
                attention_mask,
                np.asarray(outputs[1], dtype=np.float32),
                top_k_tokens=self.sparse_top_k,
            )
        else:
            sparse = [{} for _ in batch]
        return dense, sparse

    def _run_length_sorted(
        self, texts: list[str], *, want_sparse: bool
    ) -> tuple[NDArray[np.float64], list[dict[int, float]]]:
        n = len(texts)
        if n == 1:
            return self._run_batch(texts, want_sparse=want_sparse)
        # Sort by character length and cap padded batch size to prevent attention RAM spikes.
        order = sorted(range(n), key=lambda i: len(texts[i]))
        out_dense = np.empty((n, self.dim), dtype=np.float64)
        out_sparse: list[dict[int, float]] = [{} for _ in range(n)]
        max_padded_chars = 6000
        i = 0
        while i < n:
            idx_batch = [order[i]]
            i += 1
            while i < n and len(idx_batch) < self.batch_size:
                candidate_len = len(texts[order[i]])
                if (len(idx_batch) + 1) * candidate_len > max_padded_chars:
                    break
                idx_batch.append(order[i])
                i += 1
            batch_texts = [texts[idx] for idx in idx_batch]
            dense, sparse = self._run_batch(batch_texts, want_sparse=want_sparse)
            for pos, orig_idx in enumerate(idx_batch):
                out_dense[orig_idx] = dense[pos]
                if want_sparse:
                    out_sparse[orig_idx] = sparse[pos]
        return out_dense, out_sparse

    def embed(self, texts: list[str]) -> NDArray[np.float64]:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float64)
        dense, _ = self._run_length_sorted(texts, want_sparse=False)
        return dense

    def embed_sparse(self, texts: list[str]) -> list[dict[int, float]]:
        _, sparse = self.embed_dense_and_sparse(texts)
        return sparse

    def embed_dense_and_sparse(
        self, texts: list[str]
    ) -> tuple[NDArray[np.float64], list[dict[int, float]]]:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float64), []
        return self._run_length_sorted(texts, want_sparse=True)
