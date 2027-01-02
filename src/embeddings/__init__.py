"""Embedding providers (ONNX fastembed, OpenAI API, and deterministic hash baseline)."""

from src.embeddings.factory import create_embedding_provider
from src.embeddings.fastembed_provider import (
    DEFAULT_FASTEMBED_MODEL,
    MULTILINGUAL_FASTEMBED_MODEL,
    FastEmbedProvider,
)
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.embeddings.openai_provider import OpenAIEmbeddingProvider
from src.embeddings.protocol import EmbeddingProvider

__all__ = [
    "DEFAULT_FASTEMBED_MODEL",
    "MULTILINGUAL_FASTEMBED_MODEL",
    "EmbeddingProvider",
    "FastEmbedProvider",
    "HashEmbeddingProvider",
    "OpenAIEmbeddingProvider",
    "create_embedding_provider",
]
