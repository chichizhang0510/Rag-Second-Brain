"""Regression tests for corrupt PDF resilience, empty files, rel_path, and staleness."""

from __future__ import annotations

import os
from pathlib import Path

from src.embeddings.hash_provider import HashEmbeddingProvider
from src.index.store import PersistentIndexStore
from src.ingest.pipeline import ingest_directory_with_errors


def test_corrupt_pdf_is_skipped_without_crashing_sync(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "good.md").write_text("# Good\n\nRaft consensus elects a leader.\n", encoding="utf-8")
    (kb / "bad.pdf").write_bytes(b"not a real pdf junk content")

    docs, skipped = ingest_directory_with_errors(kb)
    assert len(docs) == 1
    assert len(skipped) == 1
    assert skipped[0].rel_path == "bad.pdf"

    store = PersistentIndexStore(tmp_path / ".idx")
    provider = HashEmbeddingProvider(dim=32)
    stats = store.sync_directory(kb, embedding_provider=provider, embedding_model_id="hash:32")
    assert stats.total_files == 1
    assert stats.total_chunks >= 1
    assert len(stats.skipped_files) == 1
    assert stats.skipped_files[0].rel_path == "bad.pdf"

    # Second sync should not report stale because bad.pdf is tracked as skipped
    stale = store.check_staleness(kb)
    assert stale.is_stale is False


def test_empty_file_not_recounted_as_updated_on_resync(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "empty-note.md").write_text("", encoding="utf-8")
    (kb / "real.md").write_text("# Title\n\nSome content here.\n", encoding="utf-8")

    store = PersistentIndexStore(tmp_path / ".idx")
    provider = HashEmbeddingProvider(dim=32)
    s1 = store.sync_directory(kb, embedding_provider=provider, embedding_model_id="hash:32")
    assert s1.added_files == 2

    s2 = store.sync_directory(kb, embedding_provider=provider, embedding_model_id="hash:32")
    assert s2.updated_files == 0
    assert s2.added_files == 0
    assert s2.unchanged_files == 2


def test_rel_path_preserved_and_staleness_detected(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    sub = kb / "systems" / "consensus"
    sub.mkdir(parents=True)
    note = sub / "raft.md"
    note.write_text("# Raft\n\nLeader election uses majority votes.\n", encoding="utf-8")

    store = PersistentIndexStore(tmp_path / ".idx")
    provider = HashEmbeddingProvider(dim=32)
    store.sync_directory(kb, embedding_provider=provider, embedding_model_id="hash:32")
    idx = store.load_index(embedding_provider=provider)
    assert len(idx.chunks) == 1
    assert idx.chunks[0].rel_path == "systems/consensus/raft.md"

    assert store.check_staleness(kb).is_stale is False

    # Modify file with a newer mtime
    note.write_text("# Raft\n\nQuorum requires (N/2)+1 votes.\n", encoding="utf-8")
    os.utime(note, (note.stat().st_atime + 2, note.stat().st_mtime + 2))
    stale = store.check_staleness(kb)
    assert stale.is_stale is True
    assert stale.modified_count == 1


def test_pdf_reflow_rejoins_wrapped_latin_and_cjk_lines() -> None:
    from src.ingest.pdf_loader import reflow_pdf_text

    raw_en = (
        "PKCE prevents authorization code\n"
        "interception attacks by\n"
        "binding the code challenge to the token request.\n\n"
        "It also handles hyphen-\nated words cleanly."
    )
    out_en = reflow_pdf_text(raw_en)
    assert "interception attacks by binding the code challenge" in out_en
    assert "hyphenated words cleanly." in out_en

    raw_zh = "使用代码挑战可以防\n止授权码被\n拦截攻击。"
    out_zh = reflow_pdf_text(raw_zh)
    assert "使用代码挑战可以防止授权码被拦截攻击。" == out_zh


def test_corrupt_pdf_emits_no_raw_pypdf_stderr(tmp_path: Path, capsys) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "broken.pdf").write_bytes(b"%PDF-1.4\nbroken without eof marker")
    docs, skipped = ingest_directory_with_errors(kb)
    captured = capsys.readouterr()
    assert docs == []
    assert len(skipped) == 1
    assert "EOF marker not found" not in captured.err
    assert "EOF marker not found" not in captured.out


def test_latin1_file_decoded_cleanly_with_warning(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "cafe.md").write_bytes("# Caf\xe9 Notes\n\nCr\xe8me br\xfbl\xe9e and na\xefve Bayes.\n".encode("latin-1") if False else b"# Caf\xe9 Notes\n\nCr\xe8me br\xfbl\xe9e and na\xefve Bayes.\n")
    store = PersistentIndexStore(tmp_path / ".idx")
    provider = HashEmbeddingProvider(dim=32)
    stats = store.sync_directory(kb, embedding_provider=provider, embedding_model_id="hash:32")
    assert stats.total_files == 1
    assert len(stats.encoding_warnings) == 1
    assert stats.encoding_warnings[0].rel_path == "cafe.md"
    idx = store.load_index(embedding_provider=provider)
    combined = " ".join(c.text for c in idx.chunks)
    assert "\ufffd" not in combined
    assert "naïve Bayes" in combined or "Crème" in combined


def test_empty_and_unsupported_only_folder_explains_empty_index(tmp_path: Path, capsys) -> None:
    from src.cli.app import main

    empty_kb = tmp_path / "empty_kb"
    empty_kb.mkdir()
    (empty_kb / "diagram.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    rc = main(["index", "--kb-dir", str(empty_kb), "--index-dir", str(tmp_path / ".idx"), "--embedding-provider", "hash"])
    assert rc == 0
    err = capsys.readouterr().err
    assert "Index is empty" in err
    assert "unsupported file" in err


def test_pdf_loader_strips_page_titles_and_running_headers_from_body() -> None:
    from src.ingest.pdf_loader import split_pdf_file

    pdf_path = Path("sample_corpus/08_security_auth_handbook.pdf")
    chunks = split_pdf_file(pdf_path)
    assert len(chunks) == 3
    # Page 1 title should be in heading metadata, not glued onto prose body
    assert not chunks[0].text.startswith("Web Security and Authentication Handbook")
    assert "OAuth 2.0 with PKCE" not in chunks[0].text[:80]
    assert "Public clients" in chunks[0].text
    # Page 3 title should not be glued onto "User passwords must never..."
    assert not chunks[2].text.startswith("Password Hashing and API Rate Limiting")
    assert chunks[2].text.startswith("User passwords must never")
    assert "Password Hashing" in chunks[2].heading
