"""End-to-end tests for FastAPI backend and embedded Web UI."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.config.settings import RagSettings
from src.embeddings.hash_provider import HashEmbeddingProvider


def test_api_health_stats_ingest_and_query(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    sub = kb / "systems"
    sub.mkdir(parents=True)
    note = sub / "notes.md"
    note.write_text(
        "---\ntags: [systems]\n---\n# Raft\n\nRaft elects a leader using a majority quorum and replicates logs via AppendEntries.\n",
        encoding="utf-8",
    )
    app = create_app(
        kb_dir=kb,
        index_dir=tmp_path / ".rag_index",
        embedding_provider=HashEmbeddingProvider(dim=64),
        embedding_model_id="hash:64",
        settings=RagSettings(openai_api_key="", ollama_model=""),
    )
    client = TestClient(app)

    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "Second Brain" in r_ui.text

    r_fav = client.get("/favicon.ico")
    assert r_fav.status_code == 200

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["chunks"] >= 1

    r_stats = client.get("/api/stats")
    assert r_stats.status_code == 200
    stats_body = r_stats.json()
    assert stats_body["total_documents"] == 1
    assert "systems" in stats_body["tags"]
    assert stats_body["staleness"]["is_stale"] is False

    r_ingest = client.post("/api/ingest", json={"force_rebuild": False})
    assert r_ingest.status_code == 200
    assert r_ingest.json()["unchanged_files"] == 1
    assert r_ingest.json()["skipped_files"] == []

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
    assert body["evidence_strength"] in {"high", "medium", "low"}
    assert "[1]" in body["answer"]
    assert len(body["citations"]) == 1
    assert body["citations"][0]["rel_path"] == "systems/notes.md"

    # Source viewer endpoint + path traversal protection
    r_src = client.get("/api/source", params={"rel_path": "systems/notes.md"})
    assert r_src.status_code == 200
    assert "AppendEntries" in r_src.json()["content"]
    assert client.get("/api/source", params={"rel_path": "../secret.txt"}).status_code == 400

    # Staleness detection after editing file
    note.write_text("# Raft\n\nQuorum is majority.\n", encoding="utf-8")
    os.utime(note, (note.stat().st_atime + 2, note.stat().st_mtime + 2))
    assert client.get("/api/stats").json()["staleness"]["is_stale"] is True


def test_api_error_handling_and_corrupt_pdf_resilience(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "good.md").write_text("# MVCC\n\nMVCC lets readers avoid blocking writers.\n", encoding="utf-8")
    (kb / "broken.pdf").write_bytes(b"corrupt pdf bytes")

    app = create_app(
        kb_dir=kb,
        index_dir=tmp_path / ".rag_index",
        embedding_provider=HashEmbeddingProvider(dim=64),
        embedding_model_id="hash:64",
        settings=RagSettings(openai_api_key="", ollama_model=""),
    )
    client = TestClient(app)

    r_ingest = client.post("/api/ingest", json={"force_rebuild": True})
    assert r_ingest.status_code == 200
    assert len(r_ingest.json()["skipped_files"]) == 1
    assert r_ingest.json()["skipped_files"][0]["rel_path"] == "broken.pdf"

    # Blank question -> 422
    assert client.post("/api/query", json={"question": "   "}).status_code == 422

    # Invalid file type -> 422
    assert client.post("/api/query", json={"question": "MVCC", "file_types": ["docx"]}).status_code == 422

    # Unconfigured OpenAI backend -> structured 503 instead of raw 500
    r_503 = client.post("/api/query", json={"question": "What is MVCC?", "llm_backend": "openai"})
    assert r_503.status_code == 503
    assert "local" in r_503.json()["detail"].lower()
