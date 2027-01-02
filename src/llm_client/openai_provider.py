"""OpenAI-compatible chat completion provider."""

from __future__ import annotations

from typing import Any, cast

from openai import APIError, OpenAI

from src.config.settings import RagSettings, get_settings
from src.llm_client.exceptions import (
    LLMConfigurationError,
    LLMEmptyAssistantContentError,
    map_openai_exception,
)


class OpenAILLMProvider:
    """Chat Completions via an OpenAI-compatible SDK client."""

    def __init__(
        self,
        settings: RagSettings | None = None,
        *,
        client: OpenAI | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        if client is not None:
            self._client = client
        else:
            try:
                api_key = self.settings.require_api_key()
            except ValueError as e:
                raise LLMConfigurationError(str(e)) from e
            self._client = OpenAI(
                api_key=api_key,
                base_url=self.settings.openai_base_url,
            )

    def generate(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_sec: float | None = None,
    ) -> str:
        model_f = (model or self.settings.openai_model).strip() or self.settings.openai_model
        temperature_f = (
            float(temperature)
            if temperature is not None
            else float(self.settings.openai_temperature)
        )
        max_tokens_i = (
            int(max_tokens) if max_tokens is not None else int(self.settings.openai_max_tokens)
        )
        timeout_f = (
            float(timeout_sec)
            if timeout_sec is not None
            else float(self.settings.openai_timeout_sec)
        )

        try:
            response = self._client.chat.completions.create(
                model=model_f,
                messages=cast(Any, messages),
                temperature=temperature_f,
                max_tokens=max_tokens_i,
                timeout=timeout_f,
            )
        except APIError as e:
            raise map_openai_exception(e) from e

        content: str | None = response.choices[0].message.content
        if content is None:
            rid = getattr(response, "id", "")
            raise LLMEmptyAssistantContentError(
                "Assistant message content is None (empty).",
                response_id=rid,
            )
        return content.strip()
