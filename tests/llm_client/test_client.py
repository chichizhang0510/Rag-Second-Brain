from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

import src.llm_client.client as client_mod
from src.config.settings import get_settings
from src.llm_client.exceptions import LLMConfigurationError


def test_require_api_key_raises_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    get_settings.cache_clear()
    with pytest.raises(LLMConfigurationError, match="OPENAI_API_KEY"):
        client_mod._require_api_key()


def test_require_api_key_returns_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", " sk-secret ")
    get_settings.cache_clear()
    assert client_mod._require_api_key() == "sk-secret"


@patch("src.llm_client.client.OpenAI")
def test_get_openai_client_base_url_none_when_unset(
    mock_openai: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    get_settings.cache_clear()
    mock_openai.return_value = MagicMock()
    client_mod.get_openai_client()
    mock_openai.assert_called_once_with(api_key="sk-x", base_url=None)


@patch("src.llm_client.client.OpenAI")
def test_get_openai_client_passes_base_url(
    mock_openai: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    monkeypatch.setenv("OPENAI_BASE_URL", " https://gateway.example/v1 ")
    get_settings.cache_clear()
    mock_openai.return_value = MagicMock()
    client_mod.get_openai_client()
    mock_openai.assert_called_once_with(
        api_key="sk-x", base_url="https://gateway.example/v1"
    )
