"""Documents must resolve inside the configured knowledge base before being read."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.chunking.load import iter_markdown_files
from src.config.settings import RagSettings
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.index.hybrid_store import SQLiteHybridIndexStore
from src.index.store import PersistentIndexStore
from src.ingest.pipeline import (
    UnsafeIngestPathError,
    count_unsupported_files,
    ingest_directory_records,
    ingest_directory_with_errors,
    ingest_file,
    ingest_file_records,
    iter_supported_files,
)

OUTSIDE_TEXT = "OUTSIDE_DOCUMENT_CONTENT must never be indexed."


@pytest.fixture
def corpus(tmp_path: Path) -> tuple[Path, Path]:
    kb = tmp_path / "kb"
    outside = tmp_path / "kb-outside"
    kb.mkdir()
    outside.mkdir()
    (kb / "good.md").write_text("""# Good

Raft consensus elects a leader.""", encoding="utf-8")
    (outside / "secret.md").write_text(f"""# Outside

{OUTSIDE_TEXT}""", encoding="utf-8")
    (outside / "secret.pdf").write_bytes(b"not a pdf")
    (outside / "data.bin").write_bytes(b"outside")
    return kb, outside


def test_discovery_excludes_and_reports_escaping_links(corpus: tuple[Path, Path]) -> None:
    kb, outside = corpus
    (kb / "escape.md").symlink_to(outside / "secret.md")
    (kb / "escape.pdf").symlink_to(Path("..") / "kb-outside" / "secret.pdf")
    (kb / "escape_dir").symlink_to(outside, target_is_directory=True)
    (kb / "escape.bin").symlink_to(outside / "data.bin")
    (kb / "broken.md").symlink_to(kb / "missing.md")
    (kb / "loop.md").symlink_to(kb / "loop.md")

    expected_rejected = {"escape.md", "escape.pdf", "escape_dir"}
    assert iter_supported_files(kb) == [kb / "good.md"]
    assert iter_markdown_files(kb) == [kb / "good.md"]
    assert count_unsupported_files(kb) == 0

    records, skipped, _ = ingest_directory_records(kb)
    assert {r.rel_path for r in records} == {"good.md"}
    assert expected_rejected <= {s.rel_path for s in skipped}

    for ast in (True, False):
        docs, skipped_docs = ingest_directory_with_errors(kb, use_ast_chunker=ast)
        assert [d.rel_path for d in docs] == ["good.md"]
        assert expected_rejected <= {s.rel_path for s in skipped_docs}
        for item in skipped_docs:
            assert str(outside) not in item.reason


@pytest.mark.parametrize("kind", ["file", "directory", "parent", "chain"])
def test_direct_ingestion_rejects_escaping_paths(corpus: tuple[Path, Path], kind: str) -> None:
    kb, outside = corpus
    if kind == "file":
        path = kb / "link.md"
        path.symlink_to(outside / "secret.md")
    elif kind == "directory":
        (kb / "linked").symlink_to(outside, target_is_directory=True)
        path = kb / "linked" / "secret.md"
    elif kind == "parent":
        path = kb / ".." / outside.name / "secret.md"
    else:
        (kb / "first.md").symlink_to(outside / "secret.md")
        path = kb / "second.md"
        path.symlink_to(kb / "first.md")

    with pytest.raises(UnsafeIngestPathError):
        ingest_file_records(path, kb_dir=kb)
    for ast in (True, False):
        with pytest.raises(UnsafeIngestPathError):
            ingest_file(path, kb_dir=kb, use_ast_chunker=ast)


def test_internal_links_and_symlinked_root_are_allowed(corpus: tuple[Path, Path], tmp_path: Path) -> None:
    kb, _ = corpus
    (kb / "alias.md").symlink_to(kb / "good.md")
    root_alias = tmp_path / "root_alias"
    root_alias.symlink_to(kb, target_is_directory=True)

    records, skipped, _ = ingest_directory_records(root_alias)
    assert {r.rel_path for r in records} == {"alias.md", "good.md"}
    assert skipped == []

    (kb / "alias.md").unlink()
    (kb / "other.bin").write_text("Internal linked document about Raft.", encoding="utf-8")
    (kb / "linked.txt").symlink_to(kb / "other.bin")
    store = SQLiteHybridIndexStore(tmp_path / "idx", HashEmbeddingProvider(dim=32))
    stats = store.sync_detailed(root_alias)
    assert stats.total_files == 2
    assert [d.rel_path for d in store.list_documents()] == ["good.md", "linked.txt"]
    assert stats.skipped_files == ()


def test_hidden_targets_are_not_indexed_through_links(corpus: tuple[Path, Path]) -> None:
    kb, _ = corpus
    (kb / ".private.md").write_text("""# Private

Hidden note.""", encoding="utf-8")
    (kb / "visible.md").symlink_to(kb / ".private.md")
    assert iter_supported_files(kb) == [kb / "good.md"]


def test_index_removes_document_replaced_by_external_link(corpus: tuple[Path, Path], tmp_path: Path) -> None:
    kb, outside = corpus
    changing = kb / "changing.md"
    changing.write_text(f"""# Changing

{OUTSIDE_TEXT}""", encoding="utf-8")
    store = SQLiteHybridIndexStore(tmp_path / "hybrid", HashEmbeddingProvider(dim=32))
    legacy = PersistentIndexStore(tmp_path / "legacy")
    provider = HashEmbeddingProvider(dim=32)
    store.sync_detailed(kb)
    legacy.sync_directory(kb, embedding_provider=provider, embedding_model_id="hash:32")

    changing.unlink()
    changing.symlink_to(outside / "secret.md")
    (kb / "external").symlink_to(outside, target_is_directory=True)

    assert store.check_staleness(kb).removed_count == 1
    stats = store.sync_detailed(kb)
    assert stats.removed_files == 1
    assert [d.rel_path for d in store.list_documents()] == ["good.md"]
    assert {s.rel_path for s in stats.skipped_files} == {"changing.md", "external"}
    assert not store.check_staleness(kb).is_stale

    legacy_stats = legacy.sync_directory(kb, embedding_provider=provider, embedding_model_id="hash:32")
    assert legacy_stats.total_files == 1
    assert {s.rel_path for s in legacy_stats.skipped_files} == {"changing.md", "external"}


def test_api_does_not_index_or_expose_external_links(corpus: tuple[Path, Path], tmp_path: Path) -> None:
    kb, outside = corpus
    (kb / "escape.md").symlink_to(outside / "secret.md")
    (kb / "outside_dir").symlink_to(outside, target_is_directory=True)
    app = create_app(
        kb_dir=kb,
        index_dir=tmp_path / "idx",
        embedding_provider=HashEmbeddingProvider(dim=32),
        settings=RagSettings(openai_api_key="", ollama_model=""),
    )
    client = TestClient(app)
    for force in (False, True):
        response = client.post("/api/ingest", json={"force_rebuild": force})
        assert response.status_code == 200
        assert {s["rel_path"] for s in response.json()["skipped_files"]} == {"escape.md", "outside_dir"}

    stats = client.get("/api/stats").json()
    assert [d["rel_path"] for d in stats["documents"]] == ["good.md"]
    answer = client.post(
        "/api/query",
        json={"question": "OUTSIDE_DOCUMENT_CONTENT", "llm_backend": "local"},
    )
    assert answer.status_code == 200
    # The response repeats the question; check only retrieved document content.
    assert OUTSIDE_TEXT not in json.dumps(answer.json()["citations"])
    assert client.get("/api/source", params={"rel_path": "escape.md"}).status_code == 400
