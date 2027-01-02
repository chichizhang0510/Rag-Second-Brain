"""Factory for creating embedding providers by name."""

from __future__ import annotations

from dataclasses import replace

from src.config.settings import get_settings
from src.embeddings.bge_m3_provider import DEFAULT_BGE_M3_REPO, BGEM3EmbeddingProvider
from src.embeddings.fastembed_provider import DEFAULT_FASTEMBED_MODEL, FastEmbedProvider
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.embeddings.openai_provider import OpenAIEmbeddingProvider
from src.embeddings.protocol import EmbeddingProvider
from src.embeddings.qwen3_provider import DEFAULT_QWEN3_MODEL, Qwen3EmbeddingProvider


def _is_bge_m3_model(model: str | None) -> bool:
    if not model:
        return False
    m = model.strip().lower()
    return "bge-m3" in m or m == "bge_m3"


def _is_qwen3_model(model: str | None) -> bool:
    if not model:
        return False
    m = model.strip().lower()
    return "qwen3-embedding" in m or m == "qwen3"


def create_embedding_provider(
    provider: str = "fastembed",
    *,
    model: str | None = None,
    dim: int = 256,
    output_dim: int | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    cache_dir: str | None = None,
) -> EmbeddingProvider:
    """Instantiate an EmbeddingProvider from a config identifier.

    Supported providers: 'bge-m3', 'qwen3', 'fastembed', 'hash', 'openai'.
    Passing a BGE-M3 or Qwen3 model name with provider='fastembed' also routes
    to the corresponding specialized provider automatically.
    """
    kind = provider.strip().lower()
    if kind == "hash":
        return HashEmbeddingProvider(dim=dim)
    if kind in {"bge-m3", "bge_m3"}:
        return BGEM3EmbeddingProvider(
            model_name=model or DEFAULT_BGE_M3_REPO,
            output_dim=output_dim,
            cache_dir=cache_dir,
        )
    if kind in {"qwen3", "qwen3-embedding"}:
        return Qwen3EmbeddingProvider(
            model_name=model or DEFAULT_QWEN3_MODEL,
            output_dim=output_dim,
            cache_dir=cache_dir,
        )
    if kind == "fastembed":
        if _is_bge_m3_model(model):
            return BGEM3EmbeddingProvider(
                model_name=model or DEFAULT_BGE_M3_REPO,
                output_dim=output_dim,
                cache_dir=cache_dir,
            )
        if _is_qwen3_model(model):
            return Qwen3EmbeddingProvider(
                model_name=model or DEFAULT_QWEN3_MODEL,
                output_dim=output_dim,
                cache_dir=cache_dir,
            )
        return FastEmbedProvider(
            model_name=model or DEFAULT_FASTEMBED_MODEL,
            cache_dir=cache_dir,
        )
    if kind == "openai":
        base = get_settings()
        cfg = replace(
            base,
            openai_api_key=api_key if api_key is not None else base.openai_api_key,
            openai_base_url=base_url if base_url is not None else base.openai_base_url,
            embedding_model=model or "text-embedding-3-small",
        )
        return OpenAIEmbeddingProvider(settings=cfg, dim=dim if dim > 0 else 1536)
    raise ValueError(
        f"Unknown embedding provider: {provider!r} "
        "(expected 'bge-m3', 'qwen3', 'fastembed', 'hash', or 'openai')"
    )
