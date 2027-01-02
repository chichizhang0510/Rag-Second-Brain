"""Local Ollama LLM provider via Ollama's HTTP /api/chat endpoint with SSE streaming."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator

import httpx

from src.llm_client.exceptions import LLMClientError, LLMEmptyAssistantContentError

DEFAULT_OLLAMA_MODEL = "qwen3:4b"
DEFAULT_OLLAMA_TEMPERATURE = 0.1

_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>\s*", re.IGNORECASE)
_UNCLOSED_THINK_RE = re.compile(r"<think>[\s\S]*\Z", re.IGNORECASE)


def _strip_think_tags(text: str) -> str:
    cleaned = _THINK_BLOCK_RE.sub("", text)
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    return cleaned


def _is_qwen3_model(model: str) -> bool:
    return "qwen3" in model.lower()


class _StreamThinkFilter:
    """Incremental state machine that strips <think>...</think> across streaming deltas."""

    def __init__(self) -> None:
        self._in_think = False
        self._buf = ""

    def feed(self, chunk: str) -> str:
        self._buf += chunk
        out: list[str] = []
        while self._buf:
            if self._in_think:
                end_idx = self._buf.lower().find("</think>")
                if end_idx == -1:
                    # Keep only tail that could match partial "</think>"
                    if len(self._buf) > 8:
                        self._buf = self._buf[-8:]
                    break
                self._buf = self._buf[end_idx + len("</think>") :].lstrip()
                self._in_think = False
            else:
                start_idx = self._buf.lower().find("<think>")
                if start_idx == -1:
                    # Hold back potential partial "<think>" prefix at end of buffer
                    hold = 0
                    for k in range(min(6, len(self._buf)), 0, -1):
                        if "<think>".startswith(self._buf[-k:].lower()):
                            hold = k
                            break
                    if hold:
                        out.append(self._buf[:-hold])
                        self._buf = self._buf[-hold:]
                    else:
                        out.append(self._buf)
                        self._buf = ""
                    break
                if start_idx > 0:
                    out.append(self._buf[:start_idx])
                self._buf = self._buf[start_idx + len("<think>") :]
                self._in_think = True
        return "".join(out)

    def flush(self) -> str:
        if self._in_think:
            self._buf = ""
            return ""
        rem = self._buf
        self._buf = ""
        return rem


class OllamaChatLLM:
    """Calls a local Ollama server (default http://localhost:11434) with streaming and zero API keys."""

    def __init__(
        self,
        *,
        model: str = DEFAULT_OLLAMA_MODEL,
        host: str = "http://localhost:11434",
        timeout_sec: float = 45.0,
        connect_timeout_sec: float = 3.0,
        temperature: float = DEFAULT_OLLAMA_TEMPERATURE,
        disable_thinking: bool = True,
    ) -> None:
        self.model = model
        self.host = host.rstrip("/")
        self.timeout_sec = timeout_sec
        self.connect_timeout_sec = connect_timeout_sec
        self.temperature = temperature
        self.disable_thinking = disable_thinking

    def _build_payload(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None,
        temperature: float | None,
        max_tokens: int | None,
        stream: bool,
    ) -> dict[str, object]:
        resolved_model = model or self.model
        resolved_temp = self.temperature if temperature is None else temperature
        payload: dict[str, object] = {
            "model": resolved_model,
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            "stream": stream,
        }
        if self.disable_thinking and _is_qwen3_model(resolved_model):
            payload["think"] = False

        options: dict[str, object] = {"temperature": resolved_temp}
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        payload["options"] = options
        return payload

    def _make_timeout(self, timeout_sec: float | None) -> httpx.Timeout:
        read_t = timeout_sec if timeout_sec is not None else self.timeout_sec
        return httpx.Timeout(read_t, connect=min(self.connect_timeout_sec, read_t))

    def list_models(self, *, timeout_sec: float = 2.0) -> list[str]:
        """Return installed Ollama model names from GET /api/tags, or [] if unreachable."""
        url = f"{self.host}/api/tags"
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout_sec, connect=min(1.5, timeout_sec))) as client:
                resp = client.get(url)
                resp.raise_for_status()
                data = resp.json()
        except (httpx.HTTPError, ValueError):
            return []
        models = data.get("models") if isinstance(data, dict) else None
        if not isinstance(models, list):
            return []
        names: list[str] = []
        for entry in models:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                names.append(entry["name"])
        return names

    def is_available(self, *, timeout_sec: float = 1.5) -> bool:
        """Return True if the local Ollama HTTP server responds to /api/tags."""
        url = f"{self.host}/api/tags"
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout_sec, connect=timeout_sec)) as client:
                resp = client.get(url)
                return resp.status_code == 200
        except httpx.HTTPError:
            return False

    def generate(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_sec: float | None = None,
    ) -> str:
        payload = self._build_payload(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
        )
        url = f"{self.host}/api/chat"
        try:
            with httpx.Client(timeout=self._make_timeout(timeout_sec)) as client:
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
        if not isinstance(content, str):
            raise LLMEmptyAssistantContentError("Ollama returned an empty response")
        cleaned = _strip_think_tags(content).strip() if self.disable_thinking else content.strip()
        if not cleaned:
            raise LLMEmptyAssistantContentError("Ollama returned an empty response")
        return cleaned

    def generate_stream(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_sec: float | None = None,
        on_token: Callable[[str], None] | None = None,
    ) -> Iterator[str]:
        """Stream assistant text deltas from Ollama /api/chat (NDJSON), suitable for SSE."""
        payload = self._build_payload(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )
        url = f"{self.host}/api/chat"
        think_filter = _StreamThinkFilter() if self.disable_thinking else None
        emitted_any = False

        try:
            with httpx.Client(timeout=self._make_timeout(timeout_sec)) as client:
                with client.stream("POST", url, json=payload) as resp:
                    resp.raise_for_status()
                    for raw_line in resp.iter_lines():
                        if not raw_line:
                            continue
                        try:
                            data = json.loads(raw_line)
                        except json.JSONDecodeError:
                            continue
                        msg = data.get("message") if isinstance(data, dict) else None
                        delta = msg.get("content") if isinstance(msg, dict) else None
                        if isinstance(delta, str) and delta:
                            text = think_filter.feed(delta) if think_filter is not None else delta
                            if text:
                                emitted_any = True
                                if on_token is not None:
                                    on_token(text)
                                yield text
                        if isinstance(data, dict) and data.get("done") is True:
                            break
        except httpx.TimeoutException as exc:
            raise LLMClientError(f"Ollama streaming request timed out: {exc}") from exc
        except httpx.ConnectError as exc:
            raise LLMClientError(f"Cannot connect to Ollama at {self.host}: {exc}") from exc
        except httpx.HTTPError as exc:
            raise LLMClientError(f"Ollama streaming HTTP error: {exc}") from exc

        if think_filter is not None:
            tail = think_filter.flush()
            if tail:
                emitted_any = True
                if on_token is not None:
                    on_token(tail)
                yield tail

        if not emitted_any:
            raise LLMEmptyAssistantContentError("Ollama stream returned no assistant tokens")
