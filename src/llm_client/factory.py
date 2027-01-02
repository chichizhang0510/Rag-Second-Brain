"""Factory for pluggable LLM backends (local extractive, Ollama, OpenAI-compatible)."""

from __future__ import annotations

from src.config.settings import RagSettings, get_settings
from src.embeddings.protocol import EmbeddingProvider
from src.llm_client.local_extractive import LocalExtractiveLLM
from src.llm_client.ollama_provider import DEFAULT_OLLAMA_MODEL, OllamaChatLLM
from src.llm_client.openai_provider import OpenAILLMProvider
from src.llm_client.protocol import LLMProvider


def create_llm_provider(
    backend: str = "auto",
    *,
    settings: RagSettings | None = None,
    embedding_provider: EmbeddingProvider | None = None,
) -> tuple[str, LLMProvider]:
    """Resolve and instantiate an LLMProvider.

    Returns (resolved_backend_name, provider).
    In auto mode:
    1. Uses OpenAI-compatible API if OPENAI_API_KEY is set.
    2. Else uses Ollama if OLLAMA_MODEL is set.
    3. Else falls back to LocalExtractiveLLM (100% local, zero keys).
    """
    cfg = settings or get_settings()
    choice = backend.strip().lower()

    if choice == "auto":
        if cfg.openai_api_key:
            choice = "openai"
        elif cfg.ollama_model:
            choice = "ollama"
        else:
            choice = "local"

    if choice == "local":
        return "local", LocalExtractiveLLM(embedding_provider=embedding_provider)
    if choice == "ollama":
        return "ollama", OllamaChatLLM(
            model=cfg.ollama_model or DEFAULT_OLLAMA_MODEL,
            host=cfg.ollama_host,
        )
    if choice == "openai":
        return "openai", OpenAILLMProvider()
    raise ValueError(f"Unknown LLM backend: {backend!r} (expected 'auto', 'local', 'ollama', or 'openai')")
