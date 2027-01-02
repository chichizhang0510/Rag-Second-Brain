"""End-to-end tests for FastAPI backend and embedded Web UI."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.embeddings.hash_provider import HashEmbeddingProvider


def test_api_health_stats_ingest_and_query(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "notes.md").write_text(
        "---\ntags: [systems]\n---\n# Raft\n\nRaft elects a leader using a majority quorum and replicates logs via AppendEntries.\n",
        encoding="utf-8",
    )
    app = create_app(
        kb_dir=kb,
        index_dir=tmp_path / ".rag_index",
        embedding_provider=HashEmbeddingProvider(dim=64),
        embedding_model_id="hash:64",
    )
    client = TestClient(app)

    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "Second Brain" in r_ui.text

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["chunks"] >= 1

    r_stats = client.get("/api/stats")
    assert r_stats.status_code == 200
    assert r_stats.json()["total_documents"] == 1
    assert "systems" in r_stats.json()["tags"]

    r_ingest = client.post("/api/ingest", json={"force_rebuild": False})
    assert r_ingest.status_code == 200
    assert r_ingest.json()["unchanged_files"] == 1

    r_query = client.post(
        "/api/query",
        json={
            "question": "How does Raft elect a leader?",
            "mode": "hybrid",
            "top_k": 3,
            "llm_backend": "local",
            "tags": ["systems"],
        },
    )
    assert r_query.status_code == 200
    body = r_query.json()
    assert body["grounded"] is True
    assert body["abstained"] is False
    assert "[1]" in body["answer"]
    assert len(body["citations"]) == 1
