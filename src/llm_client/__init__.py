"""Generation layer: provider protocol + local extractive, Ollama, and OpenAI backends."""

from src.llm_client.client import get_openai_client
from src.llm_client.exceptions import (
    LLMClientError,
    LLMConfigurationError,
    LLMEmptyAssistantContentError,
)
from src.llm_client.factory import create_llm_provider
from src.llm_client.fake import FakeLLMProvider
from src.llm_client.llm import generate_answer, get_default_provider, set_default_provider
from src.llm_client.local_extractive import LocalExtractiveLLM
from src.llm_client.ollama_provider import OllamaChatLLM
from src.llm_client.openai_provider import OpenAILLMProvider
from src.llm_client.protocol import LLMProvider

__all__ = [
    "FakeLLMProvider",
    "LLMClientError",
    "LLMConfigurationError",
    "LLMEmptyAssistantContentError",
    "LLMProvider",
    "LocalExtractiveLLM",
    "OllamaChatLLM",
    "OpenAILLMProvider",
    "create_llm_provider",
    "generate_answer",
    "get_default_provider",
    "get_openai_client",
    "set_default_provider",
]
