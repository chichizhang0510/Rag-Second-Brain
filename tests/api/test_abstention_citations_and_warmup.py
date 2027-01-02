"""Tests for empty citations on abstention and startup model warmup."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.cli.app import build_rag_parser
from src.embeddings.hash_provider import HashEmbeddingProvider


def test_abstention_returns_empty_citations_and_separate_low_confidence(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "notes.md").write_text("# Databases\nPostgreSQL uses MVCC for concurrent transactions.\n", encoding="utf-8")
    app = create_app(
        kb_dir=kb,
        index_dir=tmp_path / "idx",
        embedding_provider=HashEmbeddingProvider(dim=64),
    )
    client = TestClient(app)
    resp = client.post(
        "/api/query",
        json={"question": "What is the capital of Mars?", "llm_backend": "local", "top_k": 5},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["abstained"] is True
    assert body["citations"] == []
    assert body["cited_indices"] == []
    assert isinstance(body["low_confidence_candidates"], list)


def test_pipeline_warmup_and_lifespan(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "notes.md").write_text("# Notes\nSample content.\n", encoding="utf-8")
    app = create_app(
        kb_dir=kb,
        index_dir=tmp_path / "idx",
        embedding_provider=HashEmbeddingProvider(dim=64),
        warmup=True,
    )
    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
    timings = app.state.rag.pipeline.warmup()
    assert timings["total_ms"] >= 0.0


def test_cli_serve_parser_supports_warmup_flag() -> None:
    parser = build_rag_parser()
    args_default = parser.parse_args(["serve"])
    assert args_default.warmup is True
    args_no = parser.parse_args(["serve", "--no-warmup"])
    assert args_no.warmup is False
