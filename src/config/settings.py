"""Central typed settings loaded from environment with explicit defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv


def _env_str(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _env_float(name: str, default: float) -> float:
    raw = _env_str(name)
    if not raw:
        return default
    return float(raw)


def _env_int(name: str, default: int) -> int:
    raw = _env_str(name)
    if not raw:
        return default
    return int(raw)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env_str(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class RagSettings:
    """Immutable runtime configuration for the RAG stack."""

    # LLM settings
    llm_backend: str = "auto"  # auto | local | ollama | openai
    openai_api_key: str = ""
    openai_base_url: str | None = None
    openai_model: str = "gpt-4o-mini"
    openai_temperature: float = 0.2
    openai_max_tokens: int = 1024
    openai_timeout_sec: float = 60.0
    ollama_host: str = "http://localhost:11434"
    ollama_model: str = ""

    # Embedding settings
    embedding_provider: str = "bge-m3"  # bge-m3 | qwen3 | fastembed | hash | openai
    embedding_model: str = "gpahal/bge-m3-onnx-int8"
    embedding_dim: int = 1024
    embedding_output_dim: int | None = None
    use_sparse_embeddings: bool = False

    # Retrieval & rerank settings
    use_hybrid_store: bool = True
    retriever_mode: str = "hybrid"  # bm25 | dense | hybrid
    top_k: int = 5
    fusion_k: int = 20
    rrf_k: int = 60
    enable_rerank: bool = True
    rerank_backend: str = "cross-encoder"  # cross-encoder | lexical
    rerank_model: str = "BAAI/bge-reranker-v2-m3-int8"
    rerank_max_candidates: int = 16
    rerank_max_tokens: int = 512
    min_relevance_score: float = 0.0

    # Ingestion, parsing & chunking
    language: str = "en"
    pdf_parser: str = "pymupdf4llm"  # pymupdf4llm | docling | pypdf
    use_ast_chunker: bool = True
    child_target_tokens: int = 350
    child_overlap_tokens: int = 50
    parent_max_tokens: int = 1100
    max_chunk_chars: int | None = 1800
    chunk_overlap_chars: int = 200
    kb_dir: Path | None = None
    index_dir: Path | None = None
    repo_root: Path = field(default_factory=lambda: Path.cwd())

    def require_api_key(self) -> str:
        if not self.openai_api_key:
            raise ValueError(
                "OPENAI_API_KEY is not set. Create a .env in the repo root "
                "or export OPENAI_API_KEY before running."
            )
        return self.openai_api_key


@lru_cache(maxsize=1)
def get_settings(*, repo_root: Path | None = None, reload: bool = False) -> RagSettings:
    """Load settings once; pass reload=True in tests after mutating env."""
    if reload:
        get_settings.cache_clear()
    root = (repo_root or Path.cwd()).resolve()
    env_path = root / ".env"
    if env_path.is_file():
        load_dotenv(env_path, override=False)
    else:
        load_dotenv(override=False)

    base_url = _env_str("OPENAI_BASE_URL") or None
    raw_max_chunk = _env_str("RAG_MAX_CHUNK_CHARS")
    max_chunk = int(raw_max_chunk) if raw_max_chunk else 1800
    raw_index_dir = _env_str("RAG_INDEX_DIR")
    index_dir = Path(raw_index_dir).expanduser() if raw_index_dir else None

    return RagSettings(
        llm_backend=_env_str("RAG_LLM_BACKEND", "auto").lower(),
        openai_api_key=_env_str("OPENAI_API_KEY"),
        openai_base_url=base_url,
        openai_model=_env_str("OPENAI_MODEL", "gpt-4o-mini"),
        openai_temperature=_env_float("OPENAI_TEMPERATURE", 0.2),
        openai_max_tokens=_env_int("OPENAI_MAX_TOKENS", 1024),
        openai_timeout_sec=_env_float("OPENAI_TIMEOUT", 60.0),
        ollama_host=_env_str("OLLAMA_HOST", "http://localhost:11434"),
        ollama_model=_env_str("OLLAMA_MODEL", ""),
        embedding_provider=(ep := _env_str("RAG_EMBEDDING_PROVIDER", "bge-m3").lower()),
        embedding_model=_env_str(
            "RAG_EMBEDDING_MODEL",
            "gpahal/bge-m3-onnx-int8" if ep in {"bge-m3", "bge_m3"} else "",
        ),
        embedding_dim=_env_int("RAG_EMBEDDING_DIM", 1024 if ep in {"bge-m3", "bge_m3"} else 384),
        embedding_output_dim=(int(v) if (v := _env_str("RAG_EMBEDDING_OUTPUT_DIM")) else None),
        use_sparse_embeddings=_env_bool("RAG_USE_SPARSE_EMBEDDINGS", False),
        use_hybrid_store=_env_bool("RAG_USE_HYBRID_STORE", True),
        retriever_mode=_env_str("RAG_RETRIEVER_MODE", "hybrid").lower(),
        top_k=_env_int("RAG_TOP_K", 5),
        fusion_k=_env_int("RAG_FUSION_K", 20),
        rrf_k=_env_int("RAG_RRF_K", 60),
        enable_rerank=_env_bool("RAG_ENABLE_RERANK", True),
        rerank_backend=_env_str("RAG_RERANK_BACKEND", "cross-encoder").lower(),
        rerank_model=_env_str("RAG_RERANK_MODEL", "BAAI/bge-reranker-v2-m3-int8"),
        rerank_max_candidates=_env_int("RAG_RERANK_MAX_CANDIDATES", 16),
        rerank_max_tokens=_env_int("RAG_RERANK_MAX_TOKENS", 512),
        min_relevance_score=_env_float("RAG_MIN_RELEVANCE_SCORE", 0.0),
        language=_env_str("RAG_LANGUAGE", "en"),
        pdf_parser=_env_str("RAG_PDF_PARSER", "pymupdf4llm").lower(),
        use_ast_chunker=_env_bool("RAG_USE_AST_CHUNKER", True),
        child_target_tokens=_env_int("RAG_CHILD_TARGET_TOKENS", 350),
        child_overlap_tokens=_env_int("RAG_CHILD_OVERLAP_TOKENS", 50),
        parent_max_tokens=_env_int("RAG_PARENT_MAX_TOKENS", 1100),
        max_chunk_chars=max_chunk,
        chunk_overlap_chars=_env_int("RAG_CHUNK_OVERLAP_CHARS", 200),
        kb_dir=None,
        index_dir=index_dir,
        repo_root=root,
    )
