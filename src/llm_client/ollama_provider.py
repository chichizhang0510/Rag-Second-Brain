"""Local Ollama LLM provider via Ollama's HTTP /api/chat endpoint."""

from __future__ import annotations

import httpx

from src.llm_client.exceptions import LLMClientError, LLMEmptyAssistantContentError


class OllamaChatLLM:
    """Calls a local Ollama server (default http://localhost:11434) with no API key."""

    def __init__(
        self,
        *,
        model: str = "qwen2.5:7b",
        host: str = "http://localhost:11434",
        timeout_sec: float = 120.0,
    ) -> None:
        self.model = model
        self.host = host.rstrip("/")
        self.timeout_sec = timeout_sec

    def generate(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_sec: float | None = None,
    ) -> str:
        payload: dict[str, object] = {
            "model": model or self.model,
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            "stream": False,
        }
        options: dict[str, object] = {}
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        if options:
            payload["options"] = options

        url = f"{self.host}/api/chat"
        try:
            with httpx.Client(timeout=timeout_sec or self.timeout_sec) as client:
                resp = client.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json()
        except httpx.TimeoutException as exc:
            raise LLMClientError(f"Ollama request timed out: {exc}") from exc
        except httpx.ConnectError as exc:
            raise LLMClientError(f"Cannot connect to Ollama at {self.host}: {exc}") from exc
        except httpx.HTTPError as exc:
            raise LLMClientError(f"Ollama HTTP error: {exc}") from exc

        msg = data.get("message") if isinstance(data, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise LLMEmptyAssistantContentError("Ollama returned an empty response")
        return content.strip()
