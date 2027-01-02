"""Synchronous and streaming queries reject invalid requests identically."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.config.settings import RagSettings
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.query.planner import QueryPlanner
from src.query.types import QueryPlannerConfig

ENDPOINTS = ("/api/query", "/api/query/stream")


def _client(tmp_path: Path, *, empty: bool = False) -> TestClient:
    kb = tmp_path / "kb"
    kb.mkdir()
    if not empty:
        (kb / "raft.md").write_text(
            "# Raft\n\nRaft elects a leader using a majority quorum.\n",
            encoding="utf-8",
        )
    app = create_app(
        kb_dir=kb,
        index_dir=tmp_path / "index",
        embedding_provider=HashEmbeddingProvider(dim=32),
        settings=RagSettings(openai_api_key="", ollama_model=""),
    )
    return TestClient(app)


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return _client(tmp_path)


def _assert_same_error(client: TestClient, payload: dict[str, Any], status: int) -> dict[str, Any]:
    sync = client.post(ENDPOINTS[0], json=payload)
    stream = client.post(ENDPOINTS[1], json=payload)
    assert sync.status_code == stream.status_code == status
    assert sync.json() == stream.json()
    assert stream.headers["content-type"].startswith("application/json")
    body: dict[str, Any] = sync.json()
    return body


@pytest.mark.parametrize("field", ["question", "query"])
@pytest.mark.parametrize("char", ["a", "问"])
def test_overlong_queries_return_same_400(client: TestClient, field: str, char: str) -> None:
    payload = {"question": "Raft", "llm_backend": "local", field: char * 1001}
    body = _assert_same_error(client, payload, 400)
    assert set(body) == {"detail"}
    assert "1000" in body["detail"]


@pytest.mark.parametrize(
    "changes",
    [
        {"question": ""},
        {"question": "   "},
        {"question": 123},
        {"mode": "unknown"},
        {"top_k": 0},
        {"top_k": 21},
        {"language": "fr"},
        {"llm_backend": "unknown"},
        {"file_types": ["docx"]},
        {"history": ["not an object"]},
        {"query": 5},
    ],
)
def test_schema_errors_are_identical(client: TestClient, changes: dict[str, Any]) -> None:
    _assert_same_error(client, {"question": "Raft", **changes}, 422)


def test_missing_question_is_identical(client: TestClient) -> None:
    _assert_same_error(client, {}, 422)


@pytest.mark.parametrize("question", ["How does Raft elect a leader?", "a" * 1001])
def test_unconfigured_backend_fails_before_streaming(client: TestClient, question: str) -> None:
    body = _assert_same_error(client, {"question": question, "llm_backend": "openai"}, 503)
    assert set(body) == {"detail"}


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize(
    "payload",
    [
        {"question": "a" * 1000, "llm_backend": "local"},
        {"question": "  " + "a" * 1000 + "  ", "llm_backend": "local"},
        {"question": "Raft", "query": "", "llm_backend": "local", "history": [{"answer": "ignored"}]},
    ],
)
def test_valid_boundary_requests_still_succeed(
    client: TestClient, endpoint: str, payload: dict[str, Any]
) -> None:
    response = client.post(endpoint, json=payload)
    assert response.status_code == 200
    if endpoint.endswith("/stream"):
        assert "event: done" in response.text
        assert "event: error" not in response.text


def test_invalid_request_does_not_start_streaming_pipeline(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = client.app.state.rag  # type: ignore[attr-defined]

    def unexpected(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Streaming pipeline must not start for invalid input")

    monkeypatch.setattr(state.pipeline, "query_stream", unexpected)
    response = client.post(ENDPOINTS[1], json={"question": "a" * 1001})
    assert response.status_code == 400


def test_configured_query_limits_apply_to_both_endpoints(client: TestClient) -> None:
    state = client.app.state.rag  # type: ignore[attr-defined]
    planner = QueryPlanner(QueryPlannerConfig(backend="rule", max_query_chars=10))
    state.pipeline._planner_rule = planner
    body = _assert_same_error(client, {"question": "a" * 11, "llm_backend": "local"}, 400)
    assert "10 characters" in body["detail"]


def test_empty_index_rejects_invalid_queries_on_both_endpoints(tmp_path: Path) -> None:
    client = _client(tmp_path, empty=True)
    _assert_same_error(client, {"question": "a" * 1001}, 400)
    for endpoint in ENDPOINTS:
        assert client.post(endpoint, json={"question": "Raft"}).status_code == 200
