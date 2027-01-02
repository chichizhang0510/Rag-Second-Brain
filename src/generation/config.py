"""Typed configuration for Track E grounded generation, CRAG routing, and attribution."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

DEFAULT_OLLAMA_MODEL = "qwen3:4b"
SUPPORTED_OLLAMA_MODELS = ("qwen3:4b", "qwen2.5:3b", "qwen3:8b")


def _env_str(name: str, default: str) -> str:
    return (os.environ.get(name) or default).strip()


def _env_float(name: str, default: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    return float(raw) if raw else default


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    return int(raw) if raw else default


def _env_bool(name: str, default: bool) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class GenerationConfig:
    """Configuration for AnswerGenerator, CRAG routing, and attribution verification."""

    # Generation mode: auto tries Ollama first, then automatically falls back to extractive.
    mode: Literal["auto", "ollama", "extractive"] = "auto"

    # Ollama settings (recommended default: qwen3:4b, temperature 0.1, thinking disabled)
    ollama_host: str = "http://localhost:11434"
    ollama_model: str = DEFAULT_OLLAMA_MODEL
    ollama_fallback_models: tuple[str, ...] = ("qwen2.5:3b", "qwen3:8b")
    temperature: float = 0.1
    max_tokens: int = 768
    timeout_sec: float = 45.0
    connect_timeout_sec: float = 3.0
    disable_thinking: bool = True

    # Evidence windowing
    max_evidence_passages: int = 8
    max_passage_chars: int = 900

    # CRAG three-way routing thresholds (calibrated multi-signal sufficiency)
    crag_correct_threshold: float = 0.65
    crag_ambiguous_threshold: float = 0.22
    subquery_coverage_threshold: float = 0.20
    crag_dense_support_threshold: float = 0.60
    crag_margin_ratio_threshold: float = 3.0
    crag_low_rerank_floor: float = 0.025

    # Sentence-level attribution guard thresholds
    attribution_support_threshold: float = 0.35
    attribution_high_threshold: float = 0.60
    drop_unsupported_sentences: bool = True

    # Constraint conflict checking (e.g., 7-day vs 14-day, wrong entity)
    enable_constraint_check: bool = True

    @classmethod
    def from_env(cls) -> GenerationConfig:
        """Load GenerationConfig from environment variables with safe defaults."""
        raw_mode = _env_str("RAG_GEN_MODE", "auto").lower()
        mode: Literal["auto", "ollama", "extractive"]
        if raw_mode in {"ollama", "extractive", "auto"}:
            mode = raw_mode  # type: ignore[assignment]
        elif raw_mode == "local":
            mode = "extractive"
        else:
            mode = "auto"

        raw_fallbacks = _env_str("OLLAMA_FALLBACK_MODELS", "qwen2.5:3b,qwen3:8b")
        fallback_models = tuple(m.strip() for m in raw_fallbacks.split(",") if m.strip())

        return cls(
            mode=mode,
            ollama_host=_env_str("OLLAMA_HOST", "http://localhost:11434"),
            ollama_model=_env_str("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
            ollama_fallback_models=fallback_models,
            temperature=_env_float("RAG_GEN_TEMPERATURE", 0.1),
            max_tokens=_env_int("RAG_GEN_MAX_TOKENS", 768),
            timeout_sec=_env_float("OLLAMA_TIMEOUT", 45.0),
            connect_timeout_sec=_env_float("OLLAMA_CONNECT_TIMEOUT", 3.0),
            disable_thinking=_env_bool("OLLAMA_DISABLE_THINKING", True),
            max_evidence_passages=_env_int("RAG_GEN_MAX_PASSAGES", 8),
            max_passage_chars=_env_int("RAG_GEN_MAX_PASSAGE_CHARS", 900),
            crag_correct_threshold=_env_float("RAG_CRAG_CORRECT_THRESHOLD", 0.65),
            crag_ambiguous_threshold=_env_float("RAG_CRAG_AMBIGUOUS_THRESHOLD", 0.22),
            subquery_coverage_threshold=_env_float("RAG_SUBQUERY_COVERAGE_THRESHOLD", 0.20),
            attribution_support_threshold=_env_float("RAG_ATTRIBUTION_SUPPORT_THRESHOLD", 0.35),
            attribution_high_threshold=_env_float("RAG_ATTRIBUTION_HIGH_THRESHOLD", 0.60),
            drop_unsupported_sentences=_env_bool("RAG_DROP_UNSUPPORTED", True),
            enable_constraint_check=_env_bool("RAG_ENABLE_CONSTRAINT_CHECK", True),
        )
