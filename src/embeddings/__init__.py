"""Embedding providers for dense and sparse vector retrieval."""

from src.embeddings.bge_m3_provider import (
    DEFAULT_BGE_M3_REPO,
    BGEM3EmbeddingProvider,
    sparse_dot_product,
)
from src.embeddings.factory import create_embedding_provider
from src.embeddings.fastembed_provider import (
    DEFAULT_FASTEMBED_MODEL,
    ENGLISH_FASTEMBED_MODEL,
    MULTILINGUAL_FASTEMBED_MODEL,
    FastEmbedProvider,
)
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.embeddings.openai_provider import OpenAIEmbeddingProvider
from src.embeddings.protocol import (
    EmbeddingProvider,
    QueryDocumentEmbeddingProvider,
    SparseEmbeddingProvider,
)
from src.embeddings.qwen3_provider import (
    DEFAULT_QWEN3_MODEL,
    QWEN3_EMBEDDING_FULL_MODEL,
    QWEN3_EMBEDDING_QUANTIZED_MODEL,
    Qwen3EmbeddingProvider,
)

__all__ = [
    "BGEM3EmbeddingProvider",
    "DEFAULT_BGE_M3_REPO",
    "DEFAULT_FASTEMBED_MODEL",
    "DEFAULT_QWEN3_MODEL",
    "ENGLISH_FASTEMBED_MODEL",
    "EmbeddingProvider",
    "FastEmbedProvider",
    "HashEmbeddingProvider",
    "MULTILINGUAL_FASTEMBED_MODEL",
    "OpenAIEmbeddingProvider",
    "QWEN3_EMBEDDING_FULL_MODEL",
    "QWEN3_EMBEDDING_QUANTIZED_MODEL",
    "QueryDocumentEmbeddingProvider",
    "Qwen3EmbeddingProvider",
    "SparseEmbeddingProvider",
    "create_embedding_provider",
    "sparse_dot_product",
]
