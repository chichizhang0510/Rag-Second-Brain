"""Central settings loaded from environment with explicit defaults."""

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

    openai_api_key: str = ""
    openai_base_url: str | None = None
    openai_model: str = "gpt-4o-mini"
    openai_temperature: float = 0.3
    openai_max_tokens: int = 1024
    openai_timeout_sec: float = 60.0
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 256
    retriever_mode: str = "hybrid"  # bm25 | dense | hybrid
    top_k: int = 5
    fusion_k: int = 20
    rrf_k: int = 60
    enable_rerank: bool = False
    language: str = "en"
    max_chunk_chars: int | None = None
    kb_dir: Path | None = None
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
    return RagSettings(
        openai_api_key=_env_str("OPENAI_API_KEY"),
        openai_base_url=base_url,
        openai_model=_env_str("OPENAI_MODEL", "gpt-4o-mini"),
        openai_temperature=_env_float("OPENAI_TEMPERATURE", 0.3),
        openai_max_tokens=_env_int("OPENAI_MAX_TOKENS", 1024),
        openai_timeout_sec=_env_float("OPENAI_TIMEOUT", 60.0),
        embedding_model=_env_str("RAG_EMBEDDING_MODEL", "text-embedding-3-small"),
        embedding_dim=_env_int("RAG_EMBEDDING_DIM", 256),
        retriever_mode=_env_str("RAG_RETRIEVER_MODE", "hybrid").lower(),
        top_k=_env_int("RAG_TOP_K", 5),
        fusion_k=_env_int("RAG_FUSION_K", 20),
        rrf_k=_env_int("RAG_RRF_K", 60),
        enable_rerank=_env_bool("RAG_ENABLE_RERANK", False),
        language=_env_str("RAG_LANGUAGE", "en"),
        kb_dir=None,
        repo_root=root,
    )
