"""OpenAI client factory (compatibility wrapper around settings)."""

from __future__ import annotations

from openai import OpenAI

from src.config.settings import get_settings
from src.llm_client.exceptions import LLMConfigurationError


def load_dotenv_once() -> None:
    """Load .env via settings cache (idempotent)."""
    get_settings()


def _require_api_key() -> str:
    load_dotenv_once()
    try:
        return get_settings().require_api_key()
    except ValueError as e:
        raise LLMConfigurationError(str(e)) from e


def get_openai_client() -> OpenAI:
    """Construct an OpenAI-compatible client from settings."""
    settings = get_settings()
    try:
        api_key = settings.require_api_key()
    except ValueError as e:
        raise LLMConfigurationError(str(e)) from e
    return OpenAI(api_key=api_key, base_url=settings.openai_base_url)
