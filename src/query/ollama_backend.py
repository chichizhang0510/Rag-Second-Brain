"""Ollama JSON-mode query planner backend with strict schema, timeouts, and validation."""

from __future__ import annotations

import json
import logging
import re

import httpx

from src.contracts import QueryPlan
from src.query.types import ConversationTurn, DetectedLang, QueryPlannerConfig

logger = logging.getLogger(__name__)

_QUERY_PLAN_JSON_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "resolved_query": {"type": "string"},
        "sub_queries": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 4,
        },
        "is_followup": {"type": "boolean"},
        "constraints": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["resolved_query", "sub_queries", "is_followup", "constraints"],
    "additionalProperties": False,
}

_SYSTEM_PROMPT = (
    "You are a query planner for a local technical knowledge-base RAG system (English and Chinese).\n"
    "Given the user's current query and optional prior conversation turn (including cited heading_path "
    "and sibling_headings), output ONLY valid JSON matching the schema:\n"
    "- resolved_query: a clean, self-contained standalone question in the same language as the user's query. "
    "If the user asks 'And the other one?' or '那另一个呢', resolve it using sibling_headings (excluding the "
    "already-discussed topic) or the contrasting entity from the prior turn. Never concatenate the prior Q&A verbatim.\n"
    "- sub_queries: 1 to 4 focused, standalone retrieval queries covering all distinct parts of resolved_query.\n"
    "- is_followup: true if the query depends on prior conversation context, false otherwise.\n"
    "- constraints: key numbers, units, complexities, languages, or named entities (e.g. '14-day', 'O(n log n)', 'Java HashMap')."
)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


def _select_model(available_models: list[str], preferred: tuple[str, ...]) -> str | None:
    """Pick the first preferred model installed in Ollama (exact or tag-prefix match)."""
    if not available_models:
        return None
    norm_available = [(m, m.strip().lower()) for m in available_models if isinstance(m, str) and m.strip()]
    for pref in preferred:
        pref_low = pref.strip().lower()
        for raw, low in norm_available:
            if low == pref_low:
                return raw
        for raw, low in norm_available:
            if low.startswith(f"{pref_low}-") or low.startswith(f"{pref_low}:"):
                return raw
    return None


def _parse_and_validate(
    raw_content: str,
    *,
    original_query: str,
    detected_lang: DetectedLang,
    expected_followup: bool,
    rule_constraints: tuple[str, ...],
    max_query_chars: int,
    max_sub_queries: int,
) -> QueryPlan | None:
    """Strictly validate Ollama JSON output and convert to QueryPlan."""
    text = raw_content.strip()
    if not text:
        return None
    fence = _CODE_FENCE_RE.match(text)
    if fence:
        text = fence.group(1).strip()

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None

    if not isinstance(data, dict):
        return None

    resolved = data.get("resolved_query")
    if not isinstance(resolved, str) or not resolved.strip():
        return None
    resolved_clean = re.sub(r"\s+", " ", resolved.strip())
    if len(resolved_clean) > max_query_chars:
        return None

    raw_subs = data.get("sub_queries")
    if not isinstance(raw_subs, list) or not raw_subs:
        return None

    cap = max(1, min(max_sub_queries, 4))
    sub_queries: list[str] = []
    seen_subs: set[str] = set()
    for item in raw_subs:
        if not isinstance(item, str):
            return None
        s = re.sub(r"\s+", " ", item.strip())
        if not s or len(s) > max_query_chars:
            continue
        key = s.lower()
        if key not in seen_subs:
            seen_subs.add(key)
            sub_queries.append(s)
        if len(sub_queries) >= cap:
            break

    if not sub_queries:
        return None

    raw_is_followup = data.get("is_followup")
    if not isinstance(raw_is_followup, bool):
        return None

    raw_constraints = data.get("constraints")
    if not isinstance(raw_constraints, list) or not all(isinstance(c, str) for c in raw_constraints):
        return None

    # Merge deterministic rule constraints first, then LLM-extracted constraints
    merged_constraints: list[str] = list(rule_constraints)
    seen_c = {c.lower() for c in merged_constraints}
    for c in raw_constraints:
        c_clean = c.strip()
        if c_clean and c_clean.lower() not in seen_c:
            seen_c.add(c_clean.lower())
            merged_constraints.append(c_clean)

    return QueryPlan(
        original_query=original_query,
        resolved_query=resolved_clean,
        sub_queries=tuple(sub_queries),
        is_followup=raw_is_followup if expected_followup else False,
        detected_lang=detected_lang,
        constraints=tuple(merged_constraints),
    )


class OllamaQueryPlannerBackend:
    """Local Ollama JSON-mode backend preferring qwen3:4b with fallback to qwen2.5:3b."""

    def __init__(
        self,
        config: QueryPlannerConfig | None = None,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.config = config or QueryPlannerConfig()
        self._host = self.config.ollama_host.rstrip("/")
        self._http_client = http_client
        self._resolved_model: str | None = self.config.ollama_model or None
        self._model_checked: bool = bool(self._resolved_model)

    def clear_model_cache(self) -> None:
        """Reset cached model discovery so the next call re-probes /api/tags."""
        self._resolved_model = self.config.ollama_model or None
        self._model_checked = bool(self._resolved_model)

    def resolve_model(self) -> str | None:
        """Return configured model or probe Ollama /api/tags for preferred models."""
        if self._model_checked:
            return self._resolved_model
        self._model_checked = True

        url = f"{self._host}/api/tags"
        try:
            if self._http_client is not None:
                resp = self._http_client.get(url, timeout=self.config.tags_timeout_sec)
            else:
                with httpx.Client(timeout=self.config.tags_timeout_sec) as client:
                    resp = client.get(url)
            resp.raise_for_status()
            payload = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Ollama /api/tags probe failed: %s", exc)
            self._resolved_model = None
            return None

        models_raw = payload.get("models") if isinstance(payload, dict) else None
        names: list[str] = []
        if isinstance(models_raw, list):
            for entry in models_raw:
                if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                    names.append(entry["name"])

        self._resolved_model = _select_model(names, self.config.preferred_models)
        return self._resolved_model

    def _build_user_payload(
        self,
        query: str,
        history: tuple[ConversationTurn, ...],
        detected_lang: DetectedLang,
    ) -> str:
        payload: dict[str, object] = {
            "query": query,
            "detected_lang": detected_lang,
        }
        if history:
            last = history[-1]
            payload["previous_turn"] = {
                "question": last.question[:300],
                "answer_excerpt": last.answer[:240],
                "heading_path": last.heading_path,
                "sibling_headings": list(last.sibling_headings[:8]),
            }
        return json.dumps(payload, ensure_ascii=False)

    def plan(
        self,
        query: str,
        history: tuple[ConversationTurn, ...],
        *,
        detected_lang: DetectedLang,
        is_followup: bool,
        constraints: tuple[str, ...],
    ) -> QueryPlan | None:
        model = self.resolve_model()
        if not model:
            return None

        request_body: dict[str, object] = {
            "model": model,
            "stream": False,
            "format": _QUERY_PLAN_JSON_SCHEMA,
            "options": {
                "temperature": 0.0,
                "num_predict": 256,
            },
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": self._build_user_payload(query, history, detected_lang)},
            ],
        }

        url = f"{self._host}/api/chat"
        try:
            if self._http_client is not None:
                resp = self._http_client.post(url, json=request_body, timeout=self.config.timeout_sec)
            else:
                with httpx.Client(timeout=self.config.timeout_sec) as client:
                    resp = client.post(url, json=request_body)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Ollama query planner call failed (falling back to rules): %s", exc)
            return None

        msg = data.get("message") if isinstance(data, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str) or not content.strip():
            return None

        return _parse_and_validate(
            content,
            original_query=query,
            detected_lang=detected_lang,
            expected_followup=is_followup,
            rule_constraints=constraints,
            max_query_chars=self.config.max_query_chars,
            max_sub_queries=self.config.max_sub_queries,
        )
