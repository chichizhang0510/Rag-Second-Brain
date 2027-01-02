"""Ingestion diagnostics expose knowledge-base-relative paths only."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.config.settings import RagSettings
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.index.store import PersistentIndexStore
from src.ingest.paths import sanitize_ingest_message
from src.ingest.pdf_loader import parse_pdf_pages, split_pdf_to_chunk_records
from src.ingest.pipeline import ingest_directory_records, ingest_directory_with_errors


@pytest.fixture
def broken_corpus(tmp_path: Path) -> Path:
    kb = tmp_path / "My Notes"
    (kb / "nested").mkdir(parents=True)
    (kb / "nested" / "broken.pdf").write_bytes(b"corrupt pdf bytes")
    return kb


def test_ingestion_and_pdf_errors_use_relative_paths(broken_corpus: Path, tmp_path: Path) -> None:
    kb = broken_corpus
    _, skipped, _ = ingest_directory_records(kb)
    _, legacy_skipped = ingest_directory_with_errors(kb, use_ast_chunker=False)
    legacy = PersistentIndexStore(tmp_path / "legacy")
    legacy_stats = legacy.sync_directory(kb)

    for items in (skipped, legacy_skipped, list(legacy_stats.skipped_files)):
        assert len(items) == 1
        assert items[0].rel_path == "nested/broken.pdf"
        assert str(kb) not in items[0].reason
        assert str(kb.resolve()) not in items[0].reason
        assert str(tmp_path) not in items[0].reason
        assert "nested/broken.pdf" in items[0].reason

    pdf = kb / "nested" / "broken.pdf"
    with pytest.raises(ValueError) as direct:
        parse_pdf_pages(pdf)
    assert str(tmp_path) not in str(direct.value)
    with pytest.raises(ValueError) as records:
        split_pdf_to_chunk_records(pdf, rel_path="nested/broken.pdf")
    assert "nested/broken.pdf" in str(records.value)
    assert str(tmp_path) not in str(records.value)


def test_api_sanitizes_new_and_previously_persisted_diagnostics(broken_corpus: Path, tmp_path: Path) -> None:
    kb = broken_corpus
    index = tmp_path / "index"
    app = create_app(
        kb_dir=kb,
        index_dir=index,
        embedding_provider=HashEmbeddingProvider(dim=32),
        settings=RagSettings(openai_api_key="", ollama_model="", pdf_parser="pymupdf4llm"),
    )
    client = TestClient(app)
    ingested = client.post("/api/ingest", json={}).json()
    assert len(ingested["skipped_files"]) == 1
    assert str(kb.resolve()) not in json.dumps(ingested)
    assert "nested/broken.pdf" in ingested["skipped_files"][0]["reason"]

    store = app.state.rag.store
    old_reason = f"Failed to open file '{kb.resolve() / 'nested' / 'broken.pdf'}' as type pdf."
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "UPDATE meta SET value = ? WHERE key = 'skipped_files_json'",
            (json.dumps([{"rel_path": "nested/broken.pdf", "reason": old_reason}]),),
        )
        conn.execute(
            "UPDATE meta SET value = ? WHERE key = 'encoding_warnings_json'",
            (json.dumps([{"rel_path": "nested/broken.pdf", "warning": old_reason}]),),
        )

    stats = client.get("/api/stats").json()
    expected = "Failed to open file 'nested/broken.pdf' as type pdf."
    assert stats["skipped_files"] == [{"rel_path": "nested/broken.pdf", "reason": expected}]
    assert stats["encoding_warnings"] == [{"rel_path": "nested/broken.pdf", "warning": expected}]
    assert str(kb.resolve()) not in json.dumps(stats["meta"])


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Cannot read '/elsewhere/private folder/x.pdf'.", "Cannot read 'x.pdf'."),
        ("Cannot read /elsewhere/private/x.pdf.", "Cannot read x.pdf."),
        (r"Cannot read 'C:\Users\alice\x.pdf'", "Cannot read 'x.pdf'"),
        ("See https://example.com/docs and relative/x.pdf", "See https://example.com/docs and relative/x.pdf"),
    ],
)
def test_external_paths_are_reduced_to_basenames(tmp_path: Path, message: str, expected: str) -> None:
    assert sanitize_ingest_message(message, tmp_path) == expected
