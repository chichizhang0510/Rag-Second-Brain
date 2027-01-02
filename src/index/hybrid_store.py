"""Persistent SQLite (WAL + FTS5) + usearch HNSW hybrid index store.

Implements the HybridIndexStore protocol from src.contracts:
- Zero per-query BM25 rebuilds (persistent SQLite FTS5 with EN tokens + CJK bigrams).
- Persistent HNSW vector index via usearch (cosine metric, float32).
- Optional BGE-M3 sparse lexical weights fused into RRF when supported by the provider.
- SHA-256 incremental sync with deterministic index_version stamping.
- Parent-child retrieval via get_parent(parent_id).
- RRF fusion (k=60) inside search_hybrid with modes 'hybrid', 'dense', and 'bm25'.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from usearch.index import Index as UsearchIndex

from src.contracts import ChunkRecord
from src.embeddings.bge_m3_provider import sparse_dot_product
from src.embeddings.protocol import (
    EmbeddingProvider,
    QueryDocumentEmbeddingProvider,
    SparseEmbeddingProvider,
)
from src.index.store import DocumentSummary, StalenessReport, SyncStats
from src.ingest.paths import sanitize_ingest_message
from src.ingest.pipeline import (
    EncodingWarning,
    SkippedFile,
    compute_file_sha256,
    ingest_file_records,
    iter_supported_files,
    rejected_kb_paths,
    resolve_kb_path,
)

logger = logging.getLogger(__name__)

HYBRID_SCHEMA_VERSION = "hybrid-v2"

_EN_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_+./-]*")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]+")
_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_FTS_SAFE_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff\u3400-\u4dbf]+")

_HYBRID_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    rel_path TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    mtime REAL NOT NULL,
    file_type TEXT NOT NULL,
    chunk_count INTEGER NOT NULL,
    indexed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parents (
    parent_id TEXT PRIMARY KEY,
    rel_path TEXT NOT NULL,
    file_type TEXT NOT NULL,
    heading_path TEXT NOT NULL,
    contextual_header TEXT NOT NULL,
    text TEXT NOT NULL,
    sibling_headings_json TEXT NOT NULL,
    content_kind TEXT NOT NULL,
    page_number INTEGER,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    tags_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_parents_rel_path ON parents(rel_path);

CREATE TABLE IF NOT EXISTS chunks (
    key INTEGER PRIMARY KEY AUTOINCREMENT,
    chunk_id TEXT NOT NULL UNIQUE,
    parent_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    file_type TEXT NOT NULL,
    heading_path TEXT NOT NULL,
    contextual_header TEXT NOT NULL,
    text TEXT NOT NULL,
    sibling_headings_json TEXT NOT NULL,
    content_kind TEXT NOT NULL,
    page_number INTEGER,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    tags_json TEXT NOT NULL,
    sparse_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_chunks_rel_path ON chunks(rel_path);
CREATE INDEX IF NOT EXISTS idx_chunks_parent_id ON chunks(parent_id);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED,
    rel_path UNINDEXED,
    heading_tokens,
    body_tokens,
    tokenize='unicode61'
);
"""


@dataclass(frozen=True, slots=True)
class RetrievedCandidate:
    """One candidate returned by HybridIndexStore.search_hybrid."""

    chunk: ChunkRecord
    score: float
    channels: tuple[str, ...]
    dense_score: float | None = None
    bm25_score: float | None = None
    sparse_score: float | None = None
    rank: int = 0


ChunkerFn = Callable[[Path, str, str], list[ChunkRecord]]


def tokenize_for_fts5(text: str) -> str:
    """Produce space-separated FTS5 tokens: normalized EN terms + CJK bigrams.

    Preserves technical identifiers (splitting camelCase and snake_case into
    searchable sub-tokens) and emits overlapping 2-character CJK bigrams (plus
    unigrams for 1-character CJK runs) so SQLite FTS5 unicode61 scores Chinese
    and mixed EN/ZH queries accurately without per-query BM25 rebuilds.
    """
    if not text:
        return ""
    tokens: list[str] = []

    for match in _EN_TOKEN_RE.finditer(text):
        raw = match.group(0)
        lowered = raw.lower()
        clean = _FTS_SAFE_RE.sub(" ", lowered).strip()
        if clean:
            parts = clean.split()
            tokens.extend(parts)
            if len(parts) > 1:
                joined = "".join(parts)
                if joined not in parts:
                    tokens.append(joined)
        # Also split camelCase identifiers (e.g. HashMap -> hash, map)
        camel_parts = _CAMEL_SPLIT_RE.split(raw)
        if len(camel_parts) > 1:
            for cp in camel_parts:
                c = _FTS_SAFE_RE.sub("", cp.lower())
                if c and c not in tokens[-4:]:
                    tokens.append(c)

    for match in _CJK_RUN_RE.finditer(text):
        run = match.group(0)
        if len(run) == 1:
            tokens.append(run)
        else:
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])

    return " ".join(tokens)


def _build_fts_query(query: str) -> str:
    """Build a safe OR-joined FTS5 MATCH expression from tokenized query terms."""
    tok_str = tokenize_for_fts5(query)
    if not tok_str:
        return ""
    seen: list[str] = []
    seen_set: set[str] = set()
    for tok in tok_str.split():
        if tok not in seen_set:
            seen_set.add(tok)
            seen.append(tok)
    if not seen:
        return ""
    # Quote each token so FTS5 operators (AND/OR/NOT/NEAR) never cause syntax errors.
    return " OR ".join(f'"{t}"' for t in seen[:64])


def _default_file_chunker(path: Path, rel_path: str, doc_sha256: str) -> list[ChunkRecord]:
    """Default chunker using Track A AST parent-child chunker and PyMuPDF4LLM for PDFs."""
    records, _enc_warning = ingest_file_records(path, kb_dir=path.parent)
    if rel_path != path.name:
        return [
            ChunkRecord(
                chunk_id=r.chunk_id,
                parent_id=r.parent_id,
                rel_path=rel_path,
                file_type=r.file_type,
                heading_path=r.heading_path,
                contextual_header=r.contextual_header.replace(r.rel_path, rel_path, 1)
                if r.contextual_header.startswith(r.rel_path)
                else r.contextual_header,
                text=r.text,
                parent_text=r.parent_text,
                sibling_headings=r.sibling_headings,
                content_kind=r.content_kind,
                page_number=r.page_number,
                start_line=r.start_line,
                end_line=r.end_line,
                tags=r.tags,
            )
            for r in records
        ]
    return records


def _embedding_text(record: ChunkRecord) -> str:
    header = record.contextual_header.strip()
    if header and not record.text.startswith(header):
        return f"{header}\n{record.text}"
    return record.text


def _matches_filters(record: ChunkRecord, filters: dict[str, object] | None) -> bool:
    if not filters:
        return True

    ft = filters.get("file_type")
    if isinstance(ft, str) and ft.strip():
        if record.file_type.lower() != ft.strip().lower().lstrip("."):
            return False

    fts = filters.get("file_types")
    if isinstance(fts, (list, tuple, set)) and fts:
        allowed = {str(x).strip().lower().lstrip(".") for x in fts}
        if record.file_type.lower() not in allowed:
            return False

    rel = filters.get("rel_path") or filters.get("source_contains")
    if isinstance(rel, str) and rel.strip():
        if rel.strip().lower() not in record.rel_path.lower():
            return False

    heading = filters.get("heading_contains")
    if isinstance(heading, str) and heading.strip():
        if heading.strip().lower() not in record.heading_path.lower():
            return False

    kind = filters.get("content_kind")
    if isinstance(kind, str) and kind.strip():
        if record.content_kind.lower() != kind.strip().lower():
            return False

    tags = filters.get("tags")
    if isinstance(tags, (list, tuple, set)) and tags:
        wanted = {str(t).strip().lower() for t in tags}
        record_tags = {t.lower() for t in record.tags}
        if not wanted.intersection(record_tags):
            return False

    return True


def _row_to_chunk_record(row: sqlite3.Row, parent_text: str) -> ChunkRecord:
    ft_raw = str(row["file_type"])
    ft: Literal["md", "txt", "pdf"] = ft_raw if ft_raw in {"md", "txt", "pdf"} else "txt"  # type: ignore[assignment]
    ck_raw = str(row["content_kind"])
    ck: Literal["prose", "table", "code", "math", "mixed"] = (
        ck_raw if ck_raw in {"prose", "table", "code", "math", "mixed"} else "prose"  # type: ignore[assignment]
    )
    return ChunkRecord(
        chunk_id=str(row["chunk_id"]),
        parent_id=str(row["parent_id"]),
        rel_path=str(row["rel_path"]),
        file_type=ft,
        heading_path=str(row["heading_path"]),
        contextual_header=str(row["contextual_header"]),
        text=str(row["text"]),
        parent_text=parent_text,
        sibling_headings=tuple(json.loads(row["sibling_headings_json"])),
        content_kind=ck,
        page_number=int(row["page_number"]) if row["page_number"] is not None else None,
        start_line=int(row["start_line"]),
        end_line=int(row["end_line"]),
        tags=tuple(json.loads(row["tags_json"])),
    )


class SQLiteHybridIndexStore:
    """SQLite (WAL + FTS5) + usearch HNSW persistent hybrid index store."""

    def __init__(
        self,
        index_dir: str | Path,
        embedding_provider: EmbeddingProvider,
        *,
        rrf_k: int = 60,
        dense_weight: float = 1.0,
        bm25_weight: float = 1.0,
        sparse_weight: float = 0.5,
        use_sparse: bool = True,
        chunker: ChunkerFn | None = None,
    ) -> None:
        self.index_dir = Path(index_dir).resolve()
        self.db_path = self.index_dir / "hybrid_index.db"
        self.usearch_path = self.index_dir / "vectors.usearch"
        self.embedding_provider = embedding_provider
        self.rrf_k = max(1, int(rrf_k))
        self.dense_weight = float(dense_weight)
        self.bm25_weight = float(bm25_weight)
        self.sparse_weight = float(sparse_weight)
        self.use_sparse = bool(use_sparse)
        self._chunker: ChunkerFn = chunker or _default_file_chunker
        self._custom_chunker: bool = chunker is not None
        self._lock = threading.RLock()
        self._vector_index: UsearchIndex | None = None
        self.index_version: str = self._load_or_init_version()

    @property
    def _model_id(self) -> str:
        name = getattr(self.embedding_provider, "model_name", None)
        cls = type(self.embedding_provider).__name__
        return f"{cls}:{name or 'default'}:{self.embedding_provider.dim}"

    def _connect(self) -> sqlite3.Connection:
        self.index_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.executescript(_HYBRID_SCHEMA_SQL)
        return conn

    def _load_or_init_version(self) -> str:
        if not self.db_path.is_file():
            return self._compute_version_hash({})
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'index_version'").fetchone()
            if row:
                return str(row["value"])
        return self._compute_version_hash({})

    def _compute_version_hash(self, doc_hashes: dict[str, str], extra: str = "") -> str:
        h = hashlib.sha256()
        h.update(HYBRID_SCHEMA_VERSION.encode("utf-8"))
        h.update(b"|")
        h.update(self._model_id.encode("utf-8"))
        h.update(b"|")
        for rel_path in sorted(doc_hashes):
            h.update(rel_path.encode("utf-8"))
            h.update(b":")
            h.update(doc_hashes[rel_path].encode("utf-8"))
            h.update(b";")
        if extra:
            h.update(extra.encode("utf-8"))
        return h.hexdigest()[:16]

    def _new_vector_index(self) -> UsearchIndex:
        return UsearchIndex(ndim=self.embedding_provider.dim, metric="cos", dtype="f32")

    def _load_vector_index(self) -> UsearchIndex:
        if self._vector_index is not None:
            return self._vector_index
        idx = self._new_vector_index()
        if self.usearch_path.is_file():
            try:
                idx.load(str(self.usearch_path))
                if idx.ndim != self.embedding_provider.dim:
                    idx = self._new_vector_index()
            except Exception as exc:  # pragma: no cover - defensive corrupt file handling
                logger.warning("Failed to load usearch index (%s); rebuilding empty index.", exc)
                idx = self._new_vector_index()
        self._vector_index = idx
        return idx

    def _save_vector_index(self, idx: UsearchIndex) -> None:
        self.index_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = self.index_dir / f".vectors.{os.getpid()}.{threading.get_ident()}.tmp"
        idx.save(str(tmp_path))
        os.replace(str(tmp_path), str(self.usearch_path))
        self._vector_index = idx

    def _embed_docs(
        self, texts: list[str]
    ) -> tuple[NDArray[np.float32], list[dict[int, float]]]:
        if not texts:
            return np.zeros((0, self.embedding_provider.dim), dtype=np.float32), []
        if self.use_sparse and isinstance(self.embedding_provider, SparseEmbeddingProvider):
            dense, sparse = self.embedding_provider.embed_dense_and_sparse(texts)
            return np.asarray(dense, dtype=np.float32), sparse
        if isinstance(self.embedding_provider, QueryDocumentEmbeddingProvider):
            dense = self.embedding_provider.embed_documents(texts)
        else:
            dense = self.embedding_provider.embed(texts)
        return np.asarray(dense, dtype=np.float32), [{} for _ in texts]

    def _embed_query(self, query: str) -> tuple[NDArray[np.float32], dict[int, float]]:
        if self.use_sparse and isinstance(self.embedding_provider, SparseEmbeddingProvider):
            dense, sparse = self.embedding_provider.embed_dense_and_sparse([query])
            return np.asarray(dense[0], dtype=np.float32), (sparse[0] if sparse else {})
        if isinstance(self.embedding_provider, QueryDocumentEmbeddingProvider):
            dense = self.embedding_provider.embed_queries([query])
        else:
            dense = self.embedding_provider.embed([query])
        return np.asarray(dense[0], dtype=np.float32), {}

    def _meta_matches(self, conn: sqlite3.Connection) -> bool:
        rows = conn.execute("SELECT key, value FROM meta").fetchall()
        meta = {str(r["key"]): str(r["value"]) for r in rows}
        return (
            meta.get("schema_version") == HYBRID_SCHEMA_VERSION
            and meta.get("model_id") == self._model_id
        )

    def _update_meta(self, conn: sqlite3.Connection) -> str:
        doc_rows = conn.execute("SELECT rel_path, sha256 FROM documents ORDER BY rel_path").fetchall()
        doc_hashes = {str(r["rel_path"]): str(r["sha256"]) for r in doc_rows}
        chunk_count_row = conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()
        chunk_count = int(chunk_count_row["n"]) if chunk_count_row else 0
        version = self._compute_version_hash(doc_hashes, extra=f"|n={chunk_count}")
        meta_pairs = [
            ("schema_version", HYBRID_SCHEMA_VERSION),
            ("model_id", self._model_id),
            ("embedding_dim", str(self.embedding_provider.dim)),
            ("index_version", version),
            ("updated_at", datetime.now(UTC).isoformat()),
        ]
        conn.executemany(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            meta_pairs,
        )
        self.index_version = version
        return version

    def _delete_rel_paths_in_tx(
        self, conn: sqlite3.Connection, rel_paths: Sequence[str], vec_index: UsearchIndex
    ) -> int:
        removed_chunks = 0
        for rel_path in rel_paths:
            key_rows = conn.execute(
                "SELECT key FROM chunks WHERE rel_path = ?", (rel_path,)
            ).fetchall()
            keys = [int(r["key"]) for r in key_rows]
            if keys:
                removed_chunks += len(keys)
                for k in keys:
                    try:
                        vec_index.remove(k)
                    except Exception:
                        pass
            conn.execute("DELETE FROM chunks_fts WHERE rel_path = ?", (rel_path,))
            conn.execute("DELETE FROM chunks WHERE rel_path = ?", (rel_path,))
            conn.execute("DELETE FROM parents WHERE rel_path = ?", (rel_path,))
            conn.execute("DELETE FROM documents WHERE rel_path = ?", (rel_path,))
        return removed_chunks

    def _insert_records_in_tx(
        self,
        conn: sqlite3.Connection,
        records: Sequence[ChunkRecord],
        vec_index: UsearchIndex,
    ) -> int:
        if not records:
            return 0
        texts = [_embedding_text(r) for r in records]
        vectors, sparse_list = self._embed_docs(texts)

        # Upsert parents (deduplicated by parent_id)
        seen_parents: set[str] = set()
        for r in records:
            if r.parent_id in seen_parents:
                continue
            seen_parents.add(r.parent_id)
            conn.execute(
                """
                INSERT INTO parents (
                    parent_id, rel_path, file_type, heading_path, contextual_header,
                    text, sibling_headings_json, content_kind, page_number,
                    start_line, end_line, tags_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(parent_id) DO UPDATE SET
                    rel_path = excluded.rel_path,
                    file_type = excluded.file_type,
                    heading_path = excluded.heading_path,
                    contextual_header = excluded.contextual_header,
                    text = excluded.text,
                    sibling_headings_json = excluded.sibling_headings_json,
                    content_kind = excluded.content_kind,
                    page_number = excluded.page_number,
                    start_line = excluded.start_line,
                    end_line = excluded.end_line,
                    tags_json = excluded.tags_json
                """,
                (
                    r.parent_id,
                    r.rel_path,
                    r.file_type,
                    r.heading_path,
                    r.contextual_header,
                    r.parent_text or r.text,
                    json.dumps(list(r.sibling_headings), ensure_ascii=False),
                    r.content_kind,
                    r.page_number,
                    r.start_line,
                    r.end_line,
                    json.dumps(list(r.tags), ensure_ascii=False),
                ),
            )

        keys: list[int] = []
        for idx_i, r in enumerate(records):
            sparse_dict = sparse_list[idx_i]
            sparse_json = (
                json.dumps({str(k): round(float(v), 5) for k, v in sparse_dict.items()})
                if sparse_dict
                else None
            )
            cur = conn.execute(
                """
                INSERT INTO chunks (
                    chunk_id, parent_id, rel_path, file_type, heading_path,
                    contextual_header, text, sibling_headings_json, content_kind,
                    page_number, start_line, end_line, tags_json, sparse_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r.chunk_id,
                    r.parent_id,
                    r.rel_path,
                    r.file_type,
                    r.heading_path,
                    r.contextual_header,
                    r.text,
                    json.dumps(list(r.sibling_headings), ensure_ascii=False),
                    r.content_kind,
                    r.page_number,
                    r.start_line,
                    r.end_line,
                    json.dumps(list(r.tags), ensure_ascii=False),
                    sparse_json,
                ),
            )
            assert cur.lastrowid is not None
            keys.append(int(cur.lastrowid))

            heading_toks = tokenize_for_fts5(f"{r.heading_path} {r.contextual_header}")
            body_toks = tokenize_for_fts5(r.text)
            conn.execute(
                "INSERT INTO chunks_fts(chunk_id, rel_path, heading_tokens, body_tokens) "
                "VALUES (?, ?, ?, ?)",
                (r.chunk_id, r.rel_path, heading_toks, body_toks),
            )

        keys_arr = np.asarray(keys, dtype=np.uint64)
        vec_index.add(keys_arr, vectors)
        return len(records)

    def upsert_chunks(
        self,
        records: Sequence[ChunkRecord],
        *,
        doc_hashes: dict[str, str] | None = None,
    ) -> dict[str, int]:
        """Directly upsert ChunkRecords grouped by rel_path (incremental by SHA-256).

        Ideal for callers that already produced ChunkRecords (e.g. Track A's AST
        chunker or unit tests) without going through filesystem discovery.
        """
        grouped: dict[str, list[ChunkRecord]] = {}
        for r in records:
            grouped.setdefault(r.rel_path, []).append(r)

        now_iso = datetime.now(UTC).isoformat()
        added = 0
        updated = 0
        unchanged = 0
        embedded = 0

        with self._connect() as conn:
            full_rebuild = not self._meta_matches(conn)
            if full_rebuild:
                conn.execute("DELETE FROM chunks_fts")
                conn.execute("DELETE FROM chunks")
                conn.execute("DELETE FROM parents")
                conn.execute("DELETE FROM documents")
                vec_index = self._new_vector_index()
            else:
                vec_index = self._load_vector_index()

            existing = {
                str(r["rel_path"]): str(r["sha256"])
                for r in conn.execute("SELECT rel_path, sha256 FROM documents").fetchall()
            }

            for rel_path, doc_records in grouped.items():
                if doc_hashes and rel_path in doc_hashes:
                    sha = doc_hashes[rel_path]
                else:
                    h = hashlib.sha256()
                    for rec in doc_records:
                        h.update(rec.chunk_id.encode("utf-8"))
                        h.update(b"|")
                        h.update(rec.text.encode("utf-8"))
                        h.update(b"|")
                        h.update(rec.parent_text.encode("utf-8"))
                    sha = h.hexdigest()

                if not full_rebuild and existing.get(rel_path) == sha:
                    unchanged += 1
                    continue

                if rel_path in existing:
                    self._delete_rel_paths_in_tx(conn, [rel_path], vec_index)
                    updated += 1
                else:
                    added += 1

                embedded += self._insert_records_in_tx(conn, doc_records, vec_index)
                conn.execute(
                    """
                    INSERT INTO documents(rel_path, sha256, mtime, file_type, chunk_count, indexed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(rel_path) DO UPDATE SET
                        sha256 = excluded.sha256,
                        mtime = excluded.mtime,
                        file_type = excluded.file_type,
                        chunk_count = excluded.chunk_count,
                        indexed_at = excluded.indexed_at
                    """,
                    (rel_path, sha, 0.0, doc_records[0].file_type, len(doc_records), now_iso),
                )

            self._update_meta(conn)
            self._save_vector_index(vec_index)
            total_files = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
            total_chunks = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])

        return {
            "added": added,
            "updated": updated,
            "unchanged": unchanged,
            "removed": 0,
            "total_files": total_files,
            "total_chunks": total_chunks,
            "embedded_chunks": embedded,
        }

    def delete_documents(self, rel_paths: Sequence[str]) -> int:
        """Remove documents and all of their chunks, FTS entries, parents, and vectors."""
        if not rel_paths:
            return 0
        with self._lock, self._connect() as conn:
            vec_index = self._load_vector_index()
            removed = self._delete_rel_paths_in_tx(conn, rel_paths, vec_index)
            self._update_meta(conn)
            self._save_vector_index(vec_index)
        return removed

    def exists(self) -> bool:
        """Return True if the SQLite hybrid index has been initialized."""
        return self.db_path.is_file()

    def count_chunks(self) -> int:
        """Return total number of indexed child chunks."""
        if not self.db_path.is_file():
            return 0
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()
            return int(row["n"]) if row else 0

    def __len__(self) -> int:
        return self.count_chunks()

    def get_meta(self) -> dict[str, str]:
        """Return key-value metadata stored in the hybrid index."""
        if not self.db_path.is_file():
            return {}
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM meta").fetchall()
            return {str(r["key"]): str(r["value"]) for r in rows}

    def list_documents(self) -> list[DocumentSummary]:
        """Return indexed document summaries with aggregated tags."""
        if not self.db_path.is_file():
            return []
        with self._lock, self._connect() as conn:
            doc_rows = conn.execute(
                "SELECT rel_path, sha256, file_type, chunk_count, indexed_at "
                "FROM documents ORDER BY rel_path"
            ).fetchall()
            tag_rows = conn.execute(
                "SELECT rel_path, tags_json FROM chunks"
            ).fetchall()
        tags_by_doc: dict[str, set[str]] = {}
        for tr in tag_rows:
            rel = str(tr["rel_path"])
            try:
                parsed = json.loads(tr["tags_json"])
            except Exception:
                parsed = []
            if parsed:
                tags_by_doc.setdefault(rel, set()).update(str(t) for t in parsed)
        return [
            DocumentSummary(
                rel_path=str(r["rel_path"]),
                file_type=str(r["file_type"]),
                tags=tuple(sorted(tags_by_doc.get(str(r["rel_path"]), set()))),
                chunk_count=int(r["chunk_count"]),
                sha256=str(r["sha256"]),
                indexed_at=str(r["indexed_at"]),
            )
            for r in doc_rows
        ]

    def list_chunks(self, *, limit: int | None = None) -> list[ChunkRecord]:
        """Return indexed ChunkRecords (optionally capped) for diagnostics or suggestions."""
        if not self.db_path.is_file():
            return []
        sql = (
            "SELECT c.*, COALESCE(p.text, c.text) AS resolved_parent_text "
            "FROM chunks c LEFT JOIN parents p ON p.parent_id = c.parent_id "
            "ORDER BY c.key ASC"
        )
        params: tuple[object, ...] = ()
        if limit is not None and limit > 0:
            sql += " LIMIT ?"
            params = (int(limit),)
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [_row_to_chunk_record(r, str(r["resolved_parent_text"])) for r in rows]

    def check_staleness(self, kb_dir: str | Path) -> StalenessReport:
        """Compare on-disk files in kb_dir against indexed SHA-256 hashes."""
        root = Path(kb_dir).resolve()
        if not root.is_dir():
            return StalenessReport(is_stale=False, added_count=0, modified_count=0, removed_count=0)
        disk_files = {
            p.relative_to(root).as_posix(): p
            for p in iter_supported_files(root)
        }
        existing: dict[str, str] = {}
        if self.db_path.is_file():
            with self._lock, self._connect() as conn:
                existing = {
                    str(r["rel_path"]): str(r["sha256"])
                    for r in conn.execute("SELECT rel_path, sha256 FROM documents").fetchall()
                }
        added = len(set(disk_files) - set(existing))
        removed = len(set(existing) - set(disk_files))
        modified = 0
        for rel in set(disk_files) & set(existing):
            if compute_file_sha256(resolve_kb_path(disk_files[rel], root)) != existing[rel]:
                modified += 1
        return StalenessReport(
            is_stale=bool(added or modified or removed),
            added_count=added,
            modified_count=modified,
            removed_count=removed,
        )

    def sync_detailed(
        self,
        kb_dir: str | Path,
        *,
        force_rebuild: bool = False,
    ) -> SyncStats:
        """Thread-safe incremental sync with atomic vector swap, returning rich SyncStats."""
        t0 = time.perf_counter()
        root = Path(kb_dir).resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"Knowledge base directory not found: {root}")

        disk_files: dict[str, Path] = {}
        for path in iter_supported_files(root):
            rel = path.relative_to(root).as_posix()
            disk_files[rel] = path

        disk_hashes = {
            rel: compute_file_sha256(resolve_kb_path(abs_path, root))
            for rel, abs_path in disk_files.items()
        }

        now_iso = datetime.now(UTC).isoformat()
        added = 0
        updated = 0
        unchanged = 0
        removed = 0
        embedded = 0
        skipped: list[SkippedFile] = rejected_kb_paths(root)
        encoding_warnings: list[EncodingWarning] = []

        with self._lock, self._connect() as conn:
            full_rebuild = bool(force_rebuild) or not self._meta_matches(conn)
            if full_rebuild:
                conn.execute("DELETE FROM chunks_fts")
                conn.execute("DELETE FROM chunks")
                conn.execute("DELETE FROM parents")
                conn.execute("DELETE FROM documents")
                vec_index = self._new_vector_index()
            else:
                vec_index = self._load_vector_index()

            existing = {
                str(r["rel_path"]): str(r["sha256"])
                for r in conn.execute("SELECT rel_path, sha256 FROM documents").fetchall()
            }

            removed_paths = sorted(set(existing) - set(disk_files))
            if removed_paths:
                self._delete_rel_paths_in_tx(conn, removed_paths, vec_index)
                removed = len(removed_paths)

            for rel_path, abs_path in sorted(disk_files.items()):
                sha = disk_hashes[rel_path]
                if not full_rebuild and existing.get(rel_path) == sha:
                    unchanged += 1
                    continue

                try:
                    resolve_kb_path(abs_path, root)
                    if self._custom_chunker:
                        records = self._chunker(abs_path, rel_path, sha)
                        enc_warn = None
                    else:
                        records, enc_warn = ingest_file_records(abs_path, kb_dir=root)
                    if enc_warn:
                        encoding_warnings.append(EncodingWarning(rel_path=rel_path, warning=enc_warn))
                except Exception as exc:
                    reason = sanitize_ingest_message(str(exc) or exc.__class__.__name__, root, abs_path)
                    logger.warning("Skipping unreadable file %s: %s", rel_path, reason)
                    skipped.append(SkippedFile(rel_path=rel_path, reason=reason))
                    if rel_path in existing:
                        self._delete_rel_paths_in_tx(conn, [rel_path], vec_index)
                    continue

                if rel_path in existing:
                    self._delete_rel_paths_in_tx(conn, [rel_path], vec_index)
                    updated += 1
                else:
                    added += 1

                if records:
                    embedded += self._insert_records_in_tx(conn, records, vec_index)
                    file_type = records[0].file_type
                else:
                    ext = abs_path.suffix.lower().lstrip(".")
                    file_type = ext if ext in {"md", "txt", "pdf"} else "txt"  # type: ignore[assignment]

                conn.execute(
                    "INSERT INTO documents(rel_path, sha256, mtime, file_type, chunk_count, indexed_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(rel_path) DO UPDATE SET "
                    "sha256 = excluded.sha256, mtime = excluded.mtime, "
                    "file_type = excluded.file_type, chunk_count = excluded.chunk_count, "
                    "indexed_at = excluded.indexed_at",
                    (rel_path, sha, abs_path.stat().st_mtime, file_type, len(records), now_iso),
                )

            conn.execute(
                "INSERT INTO meta(key, value) VALUES('skipped_files_json', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (json.dumps([{"rel_path": s.rel_path, "reason": s.reason} for s in skipped], ensure_ascii=False),),
            )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES('encoding_warnings_json', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (json.dumps([{"rel_path": w.rel_path, "warning": w.warning} for w in encoding_warnings], ensure_ascii=False),),
            )
            self._update_meta(conn)
            self._save_vector_index(vec_index)
            total_files = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
            total_chunks = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return SyncStats(
            added_files=added,
            updated_files=updated,
            unchanged_files=unchanged,
            removed_files=removed,
            total_files=total_files,
            total_chunks=total_chunks,
            embedded_chunks=embedded,
            elapsed_ms=elapsed_ms,
            rebuilt_all=full_rebuild,
            skipped_files=tuple(skipped),
            encoding_warnings=tuple(encoding_warnings),
        )

    def sync(self, kb_dir: str | Path, *, force_rebuild: bool = False) -> dict[str, int]:
        """Incrementally synchronize the hybrid index with files in kb_dir using SHA-256."""
        stats = self.sync_detailed(kb_dir, force_rebuild=force_rebuild)
        return {
            "added": stats.added_files,
            "updated": stats.updated_files,
            "unchanged": stats.unchanged_files,
            "removed": stats.removed_files,
            "total_files": stats.total_files,
            "total_chunks": stats.total_chunks,
            "embedded_chunks": stats.embedded_chunks,
        }

    def get_parent(self, parent_id: str) -> ChunkRecord | None:
        """Retrieve the parent block as a ChunkRecord by parent_id."""
        if not self.db_path.is_file():
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM parents WHERE parent_id = ?", (parent_id,)
            ).fetchone()
            if row is None:
                return None
            ft_raw = str(row["file_type"])
            ft: Literal["md", "txt", "pdf"] = (
                ft_raw if ft_raw in {"md", "txt", "pdf"} else "txt"  # type: ignore[assignment]
            )
            ck_raw = str(row["content_kind"])
            ck: Literal["prose", "table", "code", "math", "mixed"] = (
                ck_raw if ck_raw in {"prose", "table", "code", "math", "mixed"} else "prose"  # type: ignore[assignment]
            )
            parent_text = str(row["text"])
            return ChunkRecord(
                chunk_id=str(row["parent_id"]),
                parent_id=str(row["parent_id"]),
                rel_path=str(row["rel_path"]),
                file_type=ft,
                heading_path=str(row["heading_path"]),
                contextual_header=str(row["contextual_header"]),
                text=parent_text,
                parent_text=parent_text,
                sibling_headings=tuple(json.loads(row["sibling_headings_json"])),
                content_kind=ck,
                page_number=int(row["page_number"]) if row["page_number"] is not None else None,
                start_line=int(row["start_line"]),
                end_line=int(row["end_line"]),
                tags=tuple(json.loads(row["tags_json"])),
            )

    def _fetch_records_by_keys(
        self, conn: sqlite3.Connection, keys: Sequence[int]
    ) -> dict[int, ChunkRecord]:
        if not keys:
            return {}
        placeholders = ",".join("?" for _ in keys)
        rows = conn.execute(
            f"""
            SELECT c.*, COALESCE(p.text, c.text) AS resolved_parent_text
            FROM chunks c
            LEFT JOIN parents p ON p.parent_id = c.parent_id
            WHERE c.key IN ({placeholders})
            """,
            list(keys),
        ).fetchall()
        return {int(r["key"]): _row_to_chunk_record(r, str(r["resolved_parent_text"])) for r in rows}

    def _fetch_records_by_chunk_ids(
        self, conn: sqlite3.Connection, chunk_ids: Sequence[str]
    ) -> dict[str, ChunkRecord]:
        if not chunk_ids:
            return {}
        placeholders = ",".join("?" for _ in chunk_ids)
        rows = conn.execute(
            f"""
            SELECT c.*, COALESCE(p.text, c.text) AS resolved_parent_text
            FROM chunks c
            LEFT JOIN parents p ON p.parent_id = c.parent_id
            WHERE c.chunk_id IN ({placeholders})
            """,
            list(chunk_ids),
        ).fetchall()
        return {
            str(r["chunk_id"]): _row_to_chunk_record(r, str(r["resolved_parent_text"]))
            for r in rows
        }

    def _search_bm25(
        self,
        conn: sqlite3.Connection,
        query: str,
        limit: int,
        filters: dict[str, object] | None,
    ) -> list[tuple[ChunkRecord, float]]:
        fts_expr = _build_fts_query(query)
        if not fts_expr:
            return []
        # Over-fetch when metadata filters are active so we still fill limit.
        fetch_limit = limit * 4 if filters else limit
        try:
            rows = conn.execute(
                """
                SELECT chunk_id, bm25(chunks_fts, 0.0, 0.0, 2.0, 1.0) AS rank_score
                FROM chunks_fts
                WHERE chunks_fts MATCH ?
                ORDER BY rank_score ASC
                LIMIT ?
                """,
                (fts_expr, fetch_limit),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            logger.warning("FTS5 query failed (%s) for %r", exc, query)
            return []

        if not rows:
            return []
        ids = [str(r["chunk_id"]) for r in rows]
        rec_map = self._fetch_records_by_chunk_ids(conn, ids)
        out: list[tuple[ChunkRecord, float]] = []
        for r in rows:
            cid = str(r["chunk_id"])
            rec = rec_map.get(cid)
            if rec is None or not _matches_filters(rec, filters):
                continue
            # SQLite FTS5 bm25() returns smaller (more negative) values for better matches.
            score = float(-r["rank_score"])
            out.append((rec, score))
            if len(out) >= limit:
                break
        return out

    def _search_dense(
        self,
        conn: sqlite3.Connection,
        q_vec: NDArray[np.float32],
        limit: int,
        filters: dict[str, object] | None,
    ) -> list[tuple[ChunkRecord, float]]:
        vec_index = self._load_vector_index()
        total = len(vec_index)
        if total == 0:
            return []
        fetch_k = min(total, limit * 4 if filters else limit)
        matches = vec_index.search(q_vec, fetch_k)
        keys = [int(k) for k in matches.keys]
        dists = [float(d) for d in matches.distances]
        rec_map = self._fetch_records_by_keys(conn, keys)
        out: list[tuple[ChunkRecord, float]] = []
        for k, dist in zip(keys, dists, strict=True):
            rec = rec_map.get(k)
            if rec is None or not _matches_filters(rec, filters):
                continue
            # usearch cosine distance = 1 - cosine_similarity
            sim = 1.0 - dist
            out.append((rec, sim))
            if len(out) >= limit:
                break
        return out

    def _search_sparse(
        self,
        conn: sqlite3.Connection,
        q_sparse: dict[int, float],
        limit: int,
        filters: dict[str, object] | None,
    ) -> list[tuple[ChunkRecord, float]]:
        if not q_sparse:
            return []
        rows = conn.execute(
            """
            SELECT c.*, COALESCE(p.text, c.text) AS resolved_parent_text
            FROM chunks c
            LEFT JOIN parents p ON p.parent_id = c.parent_id
            WHERE c.sparse_json IS NOT NULL
            """
        ).fetchall()
        scored: list[tuple[ChunkRecord, float]] = []
        for r in rows:
            rec = _row_to_chunk_record(r, str(r["resolved_parent_text"]))
            if not _matches_filters(rec, filters):
                continue
            raw_sparse = json.loads(r["sparse_json"])
            d_sparse = {int(k): float(v) for k, v in raw_sparse.items()}
            s = sparse_dot_product(q_sparse, d_sparse)
            if s > 0.0:
                scored.append((rec, s))
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:limit]

    def search_hybrid(
        self,
        query: str,
        *,
        top_k: int = 20,
        filters: dict[str, object] | None = None,
        mode: Literal["hybrid", "dense", "bm25"] = "hybrid",
    ) -> list[RetrievedCandidate]:
        """Search the persistent index using 'hybrid' (RRF k=60), 'dense', or 'bm25'."""
        if not query or not query.strip() or top_k <= 0 or not self.db_path.is_file():
            return []

        norm_mode = mode.strip().lower()
        if norm_mode not in {"hybrid", "dense", "bm25"}:
            raise ValueError(f"Unsupported search mode: {mode!r} (expected 'hybrid', 'dense', or 'bm25')")

        pool_k = max(top_k * 2, 40) if norm_mode == "hybrid" else top_k

        if norm_mode == "bm25":
            with self._lock, self._connect() as conn:
                bm25_hits = self._search_bm25(conn, query, top_k, filters)
            return [
                RetrievedCandidate(
                    chunk=rec,
                    score=score,
                    channels=("bm25",),
                    bm25_score=score,
                    rank=i,
                )
                for i, (rec, score) in enumerate(bm25_hits, start=1)
            ]

        q_vec, q_sparse = self._embed_query(query)

        with self._lock, self._connect() as conn:
            if norm_mode == "dense":
                dense_hits = self._search_dense(conn, q_vec, top_k, filters)
                return [
                    RetrievedCandidate(
                        chunk=rec,
                        score=score,
                        channels=("dense",),
                        dense_score=score,
                        rank=i,
                    )
                    for i, (rec, score) in enumerate(dense_hits, start=1)
                ]

            # Hybrid mode: fuse dense + persistent FTS5 BM25 (+ optional sparse) via RRF (k=60).
            dense_hits = self._search_dense(conn, q_vec, pool_k, filters)
            bm25_hits = self._search_bm25(conn, query, pool_k, filters)
            sparse_hits = (
                self._search_sparse(conn, q_sparse, pool_k, filters)
                if (self.use_sparse and q_sparse)
                else []
            )

        records_by_id: dict[str, ChunkRecord] = {}
        rrf_scores: dict[str, float] = {}
        channels_by_id: dict[str, list[str]] = {}
        dense_scores: dict[str, float] = {}
        bm25_scores: dict[str, float] = {}
        sparse_scores: dict[str, float] = {}

        def _accumulate(
            hits: list[tuple[ChunkRecord, float]],
            channel: str,
            weight: float,
            raw_store: dict[str, float],
        ) -> None:
            for rank_1, (rec, raw_score) in enumerate(hits, start=1):
                cid = rec.chunk_id
                records_by_id[cid] = rec
                rrf_scores[cid] = rrf_scores.get(cid, 0.0) + weight / (self.rrf_k + rank_1)
                ch = channels_by_id.setdefault(cid, [])
                if channel not in ch:
                    ch.append(channel)
                raw_store[cid] = raw_score

        _accumulate(dense_hits, "dense", self.dense_weight, dense_scores)
        _accumulate(bm25_hits, "bm25", self.bm25_weight, bm25_scores)
        if sparse_hits:
            _accumulate(sparse_hits, "sparse", self.sparse_weight, sparse_scores)

        ordered_ids = sorted(
            rrf_scores,
            key=lambda cid: (rrf_scores[cid], dense_scores.get(cid, -1.0), cid),
            reverse=True,
        )[:top_k]

        return [
            RetrievedCandidate(
                chunk=records_by_id[cid],
                score=rrf_scores[cid],
                channels=tuple(channels_by_id[cid]),
                dense_score=dense_scores.get(cid),
                bm25_score=bm25_scores.get(cid),
                sparse_score=sparse_scores.get(cid),
                rank=idx_1,
            )
            for idx_1, cid in enumerate(ordered_ids, start=1)
        ]
