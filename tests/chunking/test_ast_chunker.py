"""Comprehensive tests for Track A: AST parent-child chunker, CJK, LaTeX, tables, code, and PDFs."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from src.chunking.ast_chunker import (
    ChunkerConfig,
    chunk_markdown_to_records,
    chunk_records_to_legacy_chunks,
    estimate_tokens,
)
from src.contracts import ChunkRecord
from src.ingest.pdf_loader import parse_pdf_pages, split_pdf_to_chunk_records
from src.ingest.pipeline import ingest_directory_records, ingest_file, ingest_file_records


def test_h1_to_h6_hierarchy_contextual_header_and_siblings() -> None:
    md = """# Graph Algorithms

## Minimum Spanning Tree

### Kruskal's Algorithm
Sort all edges by weight and add them using Union-Find if they do not form a cycle.

### Prim's Algorithm
Grow the MST from an arbitrary starting vertex using a min-heap priority queue.

#### Complexity
With a binary heap, Prim runs in O((V + E) log V).

##### Implementation Detail
Track visited vertices in a boolean array.

###### Edge Case
Disconnected graphs yield a minimum spanning forest.
"""
    recs = chunk_markdown_to_records(
        md,
        source="graphs.md",
        rel_path="notes/graphs.md",
        config=ChunkerConfig(child_target_tokens=350, child_overlap_tokens=50, parent_max_tokens=1100),
    )
    assert recs
    assert all(isinstance(r, ChunkRecord) for r in recs)

    kruskal = next(r for r in recs if "Kruskal" in r.heading_path)
    prim = next(r for r in recs if "Prim" in r.heading_path)

    assert "Prim's Algorithm" in kruskal.sibling_headings
    assert "Kruskal's Algorithm" in prim.sibling_headings
    assert kruskal.contextual_header.startswith("Document: notes/graphs.md | Section:")
    assert "Minimum Spanning Tree > Kruskal's Algorithm" in kruskal.heading_path
    assert re.match(r"^[0-9a-f]{8}:\d+:\d+$", kruskal.chunk_id)
    assert kruskal.parent_id == ":".join(kruskal.chunk_id.split(":")[:2])


def test_code_math_and_table_blocks_are_atomic() -> None:
    md = r"""# Algorithms

## Karatsuba Multiplication

Karatsuba splits each number into two halves to reduce recursive multiplications from 4 to 3.

$$
T(n) = 3T(n/2) + O(n) = \Theta(n^{\log_2 3}) \approx \Theta(n^{1.585})
$$

```python
def karatsuba(x: int, y: int) -> int:
    if x < 10 or y < 10:
        return x * y
    m = max(len(str(x)), len(str(y))) // 2
    high1, low1 = divmod(x, 10**m)
    high2, low2 = divmod(y, 10**m)
    z0 = karatsuba(low1, low2)
    z1 = karatsuba(low1 + high1, low2 + high2)
    z2 = karatsuba(high1, high2)
    return (z2 * 10**(2 * m)) + ((z1 - z2 - z0) * 10**m) + z0
```

| Algorithm | Multiplications | Complexity |
| --- | --- | --- |
| Naive | 4 | O(n^2) |
| Karatsuba | 3 | O(n^1.585) |
"""
    recs = chunk_markdown_to_records(
        md,
        source="alg.md",
        rel_path="alg.md",
        config=ChunkerConfig(child_target_tokens=60, child_overlap_tokens=15, parent_max_tokens=1100),
    )
    assert len(recs) >= 3
    for r in recs:
        assert r.text.count("```") % 2 == 0, f"Broken code fence in {r.chunk_id}"
        assert r.text.count("$$") % 2 == 0, f"Broken display math in {r.chunk_id}"

    kinds = {r.content_kind for r in recs}
    assert "code" in kinds or "mixed" in kinds
    assert "table" in kinds
    assert "math" in kinds or "mixed" in kinds


def test_cjk_no_mid_word_or_punctuation_cuts() -> None:
    sentences = [
        "在计算机组成原理中，八位二进制补码能够表示的整数范围是从负一百二十八到正一百二十七。",
        "求一个正数的二进制补码时，先按位取反再加一即可得到对应负数的编码形式。",
        "哈希表使用拉链法解决冲突时，最坏情况下的查找时间复杂度会退化到线性级别。",
        "当装载因子超过零点七五时，Java 的 HashMap 会触发扩容操作以维持平均常数查询。",
        "一致性哈希通过引入虚拟节点，将物理服务器均匀映射到哈希环上，从而平滑负载均衡。",
        "红黑树通过着色和旋转操作保证树高始终保持在对数级别，适合有序遍历和范围查询。",
    ]
    long_cjk = "# 计算机基础\n\n## 核心笔记\n\n" + "".join(sentences * 3)
    recs = chunk_markdown_to_records(
        long_cjk,
        source="notes_zh.md",
        rel_path="notes_zh.md",
        config=ChunkerConfig(child_target_tokens=90, child_overlap_tokens=25, parent_max_tokens=400),
    )
    assert len(recs) >= 3
    for r in recs:
        stripped = r.text.strip()
        assert not re.match(r"^[，。、；：）\]】》！？]", stripped), f"Broken CJK start: {stripped[:20]}"
        assert stripped.endswith(("。", "！", "？")), f"Broken CJK end: {stripped[-20:]}"
        assert estimate_tokens(r.parent_text) <= 450


def test_pdf_pymupdf4llm_default_and_chunk_records() -> None:
    pdf_path = Path("sample_corpus/08_security_auth_handbook.pdf")
    pages = parse_pdf_pages(pdf_path, parser="pymupdf4llm")
    assert len(pages) == 3
    assert all(p.parser_used == "pymupdf4llm" for p in pages)
    assert [p.page_number for p in pages] == [1, 2, 3]

    records = split_pdf_to_chunk_records(pdf_path, rel_path="08_security_auth_handbook.pdf")
    assert len(records) >= 3
    assert all(r.file_type == "pdf" for r in records)
    assert all(r.page_number in {1, 2, 3} for r in records)
    assert all("Page:" in r.contextual_header for r in records)
    assert any("PKCE" in r.text for r in records)
    assert any("Argon2id" in r.text for r in records)


def test_pdf_docling_optional_extra_clear_error_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def _block_docling(name: str, *args: object, **kwargs: object):
        if name == "docling" or name.startswith("docling."):
            raise ImportError("No module named 'docling'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", _block_docling)
    with pytest.raises(ImportError, match=r"rag-second-brain\[docling\]"):
        parse_pdf_pages(Path("sample_corpus/08_security_auth_handbook.pdf"), parser="docling")


def test_thin_legacy_adapter_behind_config_flag(tmp_path: Path) -> None:
    md = tmp_path / "sample.md"
    md.write_text("---\ntags: [db]\n---\n# Storage\n\n## WAL\nWrite-ahead logging ensures durability.\n", encoding="utf-8")

    records, enc_warn = ingest_file_records(md, kb_dir=tmp_path)
    assert enc_warn is None
    assert len(records) == 1
    assert records[0].tags == ("db",)

    doc = ingest_file(md, kb_dir=tmp_path, use_ast_chunker=True)
    assert len(doc.chunks) == 1
    assert doc.chunks[0].chunk_id == records[0].chunk_id
    assert doc.chunks[0].tags == ("db",)

    adapted = chunk_records_to_legacy_chunks(records)
    assert adapted[0].heading_path == records[0].heading_path


def test_knowledge_base_zero_broken_fragments() -> None:
    kb_dir = Path("knowledge_base")
    if not kb_dir.is_dir():
        pytest.skip("knowledge_base directory not present")
    recs, skipped, _warns = ingest_directory_records(kb_dir)
    assert len(recs) > 400
    assert skipped == []
    for r in recs:
        assert r.text.count("```") % 2 == 0, f"Unclosed code fence in {r.chunk_id}"
        assert r.text.count("$$") % 2 == 0, f"Unclosed display math in {r.chunk_id}"
        assert not re.match(r"^[，。、；：）\]】》！？]", r.text.strip()), f"Broken CJK punct start in {r.chunk_id}"
        assert estimate_tokens(r.parent_text) <= 1100, f"Oversized parent {r.parent_id}: {estimate_tokens(r.parent_text)}"
