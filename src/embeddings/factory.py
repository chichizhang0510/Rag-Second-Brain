"""Factory for creating embedding providers by name."""

from __future__ import annotations

from dataclasses import replace

from src.config.settings import get_settings
from src.embeddings.fastembed_provider import DEFAULT_FASTEMBED_MODEL, FastEmbedProvider
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.embeddings.openai_provider import OpenAIEmbeddingProvider
from src.embeddings.protocol import EmbeddingProvider


def create_embedding_provider(
    provider: str = "fastembed",
    *,
    model: str | None = None,
    dim: int = 256,
    api_key: str | None = None,
    base_url: str | None = None,
) -> EmbeddingProvider:
    """Instantiate an EmbeddingProvider from a config identifier."""
    kind = provider.strip().lower()
    if kind == "hash":
        return HashEmbeddingProvider(dim=dim)
    if kind == "fastembed":
        return FastEmbedProvider(model_name=model or DEFAULT_FASTEMBED_MODEL)
    if kind == "openai":
        base = get_settings()
        cfg = replace(
            base,
            openai_api_key=api_key if api_key is not None else base.openai_api_key,
            openai_base_url=base_url if base_url is not None else base.openai_base_url,
            embedding_model=model or "text-embedding-3-small",
        )
        return OpenAIEmbeddingProvider(settings=cfg, dim=dim if dim > 0 else 1536)
    raise ValueError(f"Unknown embedding provider: {provider!r} (expected 'fastembed', 'hash', or 'openai')")
