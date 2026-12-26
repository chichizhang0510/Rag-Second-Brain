from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest
from openai import APIError

from src.config.settings import RagSettings, get_settings
from src.llm_client import llm as llm_mod
from src.llm_client.exceptions import (
    LLMClientError,
    LLMConfigurationError,
    LLMEmptyAssistantContentError,
)
from src.llm_client.openai_provider import OpenAILLMProvider


def test_missing_api_key_raises(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    get_settings.cache_clear()
    llm_mod.set_default_provider(None)
    with pytest.raises(LLMConfigurationError, match="OPENAI_API_KEY"):
        llm_mod.generate_answer([{"role": "user", "content": "hi"}])


def test_generate_answer_returns_stripped_content(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")
    get_settings.cache_clear()

    fake_client = MagicMock()
    fake_client.chat.completions.create.return_value = MagicMock(
        id="resp-1",
        choices=[MagicMock(message=MagicMock(content="  hello  "))],
    )
    settings = RagSettings(openai_api_key="sk-test-key")
    provider = OpenAILLMProvider(settings, client=fake_client)
    llm_mod.set_default_provider(provider)

    out = llm_mod.generate_answer([{"role": "user", "content": "hi"}])
    assert out == "hello"
    fake_client.chat.completions.create.assert_called_once()
    _, kwargs = fake_client.chat.completions.create.call_args
    assert kwargs["messages"] == [{"role": "user", "content": "hi"}]
    assert "model" in kwargs


def test_generate_answer_maps_openai_api_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")
    get_settings.cache_clear()

    api_err = APIError("boom", httpx.Request("GET", "http://localhost"), body=None)
    fake_client = MagicMock()
    fake_client.chat.completions.create.side_effect = api_err
    settings = RagSettings(openai_api_key="sk-test-key")
    provider = OpenAILLMProvider(settings, client=fake_client)
    llm_mod.set_default_provider(provider)

    with pytest.raises(LLMClientError) as exc_info:
        llm_mod.generate_answer([{"role": "user", "content": "hi"}])
    assert exc_info.value.__cause__ is api_err


def test_generate_answer_raises_when_assistant_content_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")
    get_settings.cache_clear()

    fake_client = MagicMock()
    fake_client.chat.completions.create.return_value = MagicMock(
        id="resp-empty",
        choices=[MagicMock(message=MagicMock(content=None))],
    )
    settings = RagSettings(openai_api_key="sk-test-key")
    provider = OpenAILLMProvider(settings, client=fake_client)
    llm_mod.set_default_provider(provider)

    with pytest.raises(LLMEmptyAssistantContentError, match="content is None") as exc_info:
        llm_mod.generate_answer([{"role": "user", "content": "hi"}])
    assert exc_info.value.response_id == "resp-empty"
