"""Legacy resolvers kept for compatibility; prefer RagSettings for new code."""

from __future__ import annotations

import os

DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_TEMPERATURE = 0.3
DEFAULT_MAX_TOKENS = 1024
DEFAULT_TIMEOUT_SEC = 60.0


def _resolve_model(explicit: str | None) -> str:
    if explicit is not None and explicit.strip():
        return explicit.strip()
    env = (os.environ.get("OPENAI_MODEL") or "").strip()
    return env or DEFAULT_MODEL


def _resolve_temperature(explicit: float | None) -> float:
    if explicit is not None:
        return float(explicit)
    env = (os.environ.get("OPENAI_TEMPERATURE") or "").strip()
    if env:
        return float(env)
    return float(DEFAULT_TEMPERATURE)


def _resolve_max_tokens(explicit: int | None) -> int:
    if explicit is not None:
        return int(explicit)
    env = (os.environ.get("OPENAI_MAX_TOKENS") or "").strip()
    if env:
        return int(env)
    return int(DEFAULT_MAX_TOKENS)


def _resolve_timeout_sec(explicit: float | None) -> float:
    if explicit is not None:
        return float(explicit)
    env = (os.environ.get("OPENAI_TIMEOUT") or "").strip()
    if env:
        return float(env)
    return float(DEFAULT_TIMEOUT_SEC)
