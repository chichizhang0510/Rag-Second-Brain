"""Deterministic fake LLM for offline tests."""

from __future__ import annotations

import re


class FakeLLMProvider:
    """Returns a canned grounded answer citing available [n] markers."""

    def __init__(self, template: str | None = None) -> None:
        self.template = template

    def generate(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_sec: float | None = None,
    ) -> str:
        _ = (model, temperature, max_tokens, timeout_sec)
        if self.template is not None:
            return self.template
        user = next((m["content"] for m in messages if m.get("role") == "user"), "")
        markers = sorted({int(m) for m in re.findall(r"\[(\d+)\]", user)}, key=int)
        if not markers:
            return "No relevant retrieved context; cannot answer from notes."
        cites = " ".join(f"[{n}]" for n in markers[:3])
        return f"Based on the retrieved notes {cites}, here is a grounded summary."
