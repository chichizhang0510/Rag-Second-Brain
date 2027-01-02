"""Tests for multi-format ingestion (Markdown frontmatter, PDF, TXT, SHA-256)."""

from __future__ import annotations

from pathlib import Path

from src.ingest.frontmatter import parse_frontmatter
from src.ingest.pipeline import compute_file_sha256, ingest_directory, ingest_file


def test_parse_frontmatter_tags_and_body() -> None:
    raw = "---\ntitle: Graph Notes\ntags: [Algorithms, CS]\n---\n# Intro\nHello\n"
    res = parse_frontmatter(raw)
    assert res.title == "Graph Notes"
    assert res.tags == ("algorithms", "cs")
    assert res.body_start_line == 5
    assert "# Intro" in res.body


def test_ingest_markdown_and_txt(tmp_path: Path) -> None:
    md = tmp_path / "note.md"
    md.write_text("---\ntags: [ai, rag]\n---\n# Hybrid\n\nBM25 and dense vectors.\n", encoding="utf-8")
    txt = tmp_path / "scratch.txt"
    txt.write_text("First paragraph about caching.\n\nSecond paragraph about indexing.", encoding="utf-8")

    docs = ingest_directory(tmp_path, max_chunk_chars=500)
    assert len(docs) == 2
    by_type = {d.file_type: d for d in docs}
    assert set(by_type) == {"md", "txt"}
    assert by_type["md"].tags == ("ai", "rag")
    assert by_type["md"].chunks[0].tags == ("ai", "rag")
    assert len(by_type["md"].sha256) == 64
    assert compute_file_sha256(md) == by_type["md"].sha256
    assert len(by_type["txt"].chunks) >= 1


def test_ingest_bundled_sample_pdf() -> None:
    pdf_path = Path("sample_corpus/08_security_auth_handbook.pdf")
    doc = ingest_file(pdf_path, max_chunk_chars=1800)
    assert doc.file_type == "pdf"
    assert len(doc.chunks) == 3
    assert [c.page for c in doc.chunks] == [1, 2, 3]
    assert "PKCE" in doc.chunks[0].text
