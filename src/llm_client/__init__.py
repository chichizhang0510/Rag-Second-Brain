"""Generation layer: provider protocol + OpenAI-compatible backend."""

from src.llm_client.client import get_openai_client
from src.llm_client.exceptions import (
    LLMClientError,
    LLMConfigurationError,
    LLMEmptyAssistantContentError,
)
from src.llm_client.fake import FakeLLMProvider
from src.llm_client.llm import generate_answer, get_default_provider, set_default_provider
from src.llm_client.openai_provider import OpenAILLMProvider
from src.llm_client.protocol import LLMProvider

__all__ = [
    "generate_answer",
    "get_openai_client",
    "get_default_provider",
    "set_default_provider",
    "LLMProvider",
    "OpenAILLMProvider",
    "FakeLLMProvider",
    "LLMClientError",
    "LLMConfigurationError",
    "LLMEmptyAssistantContentError",
]
