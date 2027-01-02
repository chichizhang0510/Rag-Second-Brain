"""Call Chat Completions through the configured LLM provider."""

from __future__ import annotations

from src.llm_client.openai_provider import OpenAILLMProvider
from src.llm_client.protocol import LLMProvider

_default_provider: LLMProvider | None = None


def set_default_provider(provider: LLMProvider | None) -> None:
    """Override the process-wide default provider (tests / DI)."""
    global _default_provider
    _default_provider = provider


def get_default_provider() -> LLMProvider:
    global _default_provider
    if _default_provider is None:
        _default_provider = OpenAILLMProvider()
    return _default_provider


def generate_answer(
    messages: list[dict[str, str]],
    *,
    model: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    timeout_sec: float | None = None,
    provider: LLMProvider | None = None,
) -> str:
    """Generate assistant text; does not swallow provider exceptions."""
    backend = provider or get_default_provider()
    return backend.generate(
        messages,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout_sec=timeout_sec,
    )
