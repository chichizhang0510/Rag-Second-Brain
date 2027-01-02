"""Persistent incremental SQLite + NumPy index with SHA-256 content hashing."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from src.chunking.types import Chunk
from src.embeddings.protocol import EmbeddingProvider
from src.index.corpus import ChunkIndex
from src.ingest.paths import sanitize_ingest_message
from src.ingest.pipeline import (
    EncodingWarning,
    SkippedFile,
    UnsafeIngestPathError,
    compute_file_sha256,
    ingest_file,
    iter_supported_files,
    rejected_kb_paths,
    resolve_kb_path,
)

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    rel_path TEXT PRIMARY KEY,
    abs_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    mtime REAL NOT NULL,
    file_type TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    chunk_count INTEGER NOT NULL,
    indexed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    pos INTEGER PRIMARY KEY,
    chunk_id TEXT NOT NULL UNIQUE,
    rel_path TEXT NOT NULL,
    source TEXT NOT NULL,
    heading TEXT NOT NULL,
    heading_path TEXT NOT NULL,
    text TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    file_type TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    page INTEGER,
    content_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_rel_path ON chunks(rel_path);
"""


@dataclass(frozen=True)
class SyncStats:
    added_files: int
    updated_files: int
    unchanged_files: int
    removed_files: int
    total_files: int
    total_chunks: int
    embedded_chunks: int
    elapsed_ms: float
    rebuilt_all: bool = False
    skipped_files: tuple[SkippedFile, ...] = ()
    encoding_warnings: tuple[EncodingWarning, ...] = ()


@dataclass(frozen=True)
class DocumentSummary:
    rel_path: str
    file_type: str
    tags: tuple[str, ...]
    chunk_count: int
    sha256: str
    indexed_at: str


@dataclass(frozen=True)
class StalenessReport:
    is_stale: bool
    added_count: int
    modified_count: int
    removed_count: int


class PersistentIndexStore:
    """SQLite metadata/chunk store paired with a contiguous float32 NumPy vector matrix."""

    def __init__(self, index_dir: Path) -> None:
        self.index_dir = index_dir.resolve()
        self.db_path = self.index_dir / "index.db"
        self.vectors_path = self.index_dir / "vectors.npy"

    def _connect(self) -> sqlite3.Connection:
        self.index_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA_SQL)
        return conn

    def exists(self) -> bool:
        return self.db_path.is_file()

    def get_meta(self) -> dict[str, str]:
        if not self.exists():
            return {}
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM meta").fetchall()
            return {r["key"]: r["value"] for r in rows}

    def list_documents(self) -> list[DocumentSummary]:
        if not self.exists():
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT rel_path, file_type, tags_json, chunk_count, sha256, indexed_at "
                "FROM documents ORDER BY rel_path"
            ).fetchall()
            return [
                DocumentSummary(
                    rel_path=r["rel_path"],
                    file_type=r["file_type"],
                    tags=tuple(json.loads(r["tags_json"])),
                    chunk_count=int(r["chunk_count"]),
                    sha256=r["sha256"],
                    indexed_at=r["indexed_at"],
                )
                for r in rows
            ]

    def check_staleness(self, kb_dir: Path) -> StalenessReport:
        """Fast mtime + path check to detect unindexed changes on disk."""
        kb_dir = kb_dir.resolve()
        if not kb_dir.is_dir():
            return StalenessReport(is_stale=False, added_count=0, modified_count=0, removed_count=0)
        disk_files = {p.relative_to(kb_dir).as_posix(): p for p in iter_supported_files(kb_dir)}
        if not self.exists():
            return StalenessReport(
                is_stale=bool(disk_files),
                added_count=len(disk_files),
                modified_count=0,
                removed_count=0,
            )
        with self._connect() as conn:
            indexed = {
                r["rel_path"]: float(r["mtime"])
                for r in conn.execute("SELECT rel_path, mtime FROM documents").fetchall()
            }
            skipped_raw = conn.execute("SELECT value FROM meta WHERE key = 'skipped_files_json'").fetchone()
            skipped_paths: set[str] = set()
            if skipped_raw:
                try:
                    skipped_paths = {item["rel_path"] for item in json.loads(skipped_raw["value"])}
                except Exception:
                    skipped_paths = set()

        added = 0
        modified = 0
        for rel, path in disk_files.items():
            if rel in skipped_paths:
                continue
            prev_mtime = indexed.get(rel)
            if prev_mtime is None:
                added += 1
            else:
                try:
                    cur_mtime = path.stat().st_mtime
                except OSError:
                    continue
                if abs(cur_mtime - prev_mtime) > 1e-3:
                    modified += 1
        removed = len(set(indexed) - set(disk_files))
        return StalenessReport(
            is_stale=(added + modified + removed) > 0,
            added_count=added,
            modified_count=modified,
            removed_count=removed,
        )

    def sync_directory(
        self,
        kb_dir: Path,
        *,
        embedding_provider: EmbeddingProvider | None = None,
        embedding_model_id: str = "none",
        max_chunk_chars: int | None = 1800,
        overlap_chars: int = 200,
        include_heading: bool = True,
        force_rebuild: bool = False,
    ) -> SyncStats:
        """Incrementally sync kb_dir into SQLite + vectors.npy using file SHA-256."""
        t0 = time.perf_counter()
        kb_dir = kb_dir.resolve()
        files = iter_supported_files(kb_dir)
        disk_rel_to_path = {p.relative_to(kb_dir).as_posix(): p for p in files}

        with self._connect() as conn:
            meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta").fetchall()}
            prev_model = meta.get("embedding_model_id", "")
            prev_dim = int(meta.get("embedding_dim", "0") or 0)
            target_dim = embedding_provider.dim if embedding_provider is not None else 0

            model_changed = (
                force_rebuild
                or (embedding_provider is not None and (prev_model != embedding_model_id or prev_dim != target_dim))
                or (embedding_provider is not None and not self.vectors_path.is_file() and prev_dim > 0)
            )

            existing_docs: dict[str, str] = {}
            existing_chunks_by_rel: dict[str, list[tuple[Chunk, NDArray[np.float32] | None]]] = {}

            if not model_changed:
                for r in conn.execute("SELECT rel_path, sha256 FROM documents").fetchall():
                    existing_docs[r["rel_path"]] = r["sha256"]

                old_vectors: NDArray[np.float32] | None = None
                if self.vectors_path.is_file():
                    old_vectors = np.load(self.vectors_path)

                for r in conn.execute("SELECT * FROM chunks ORDER BY pos").fetchall():
                    pos = int(r["pos"])
                    chunk = Chunk(
                        chunk_id=r["chunk_id"],
                        source=r["source"],
                        heading=r["heading"],
                        heading_path=r["heading_path"],
                        text=r["text"],
                        start_line=int(r["start_line"]),
                        end_line=int(r["end_line"]),
                        file_type=r["file_type"],
                        tags=tuple(json.loads(r["tags_json"])),
                        page=int(r["page"]) if r["page"] is not None else None,
                        content_hash=r["content_hash"],
                        rel_path=r["rel_path"],
                    )
                    vec = old_vectors[pos] if (old_vectors is not None and pos < len(old_vectors)) else None
                    existing_chunks_by_rel.setdefault(r["rel_path"], []).append((chunk, vec))

            added = 0
            updated = 0
            unchanged = 0
            removed = len(set(existing_docs) - set(disk_rel_to_path))
            skipped: list[SkippedFile] = rejected_kb_paths(kb_dir)
            encoding_warnings: list[EncodingWarning] = []

            now_iso = datetime.now(UTC).isoformat()
            new_doc_rows: list[tuple[str, str, str, float, str, str, int, str]] = []
            final_chunks: list[tuple[str, Chunk]] = []
            final_vectors: list[NDArray[np.float32] | None] = []
            chunks_to_embed_indices: list[int] = []
            texts_to_embed: list[str] = []

            for rel_path in sorted(disk_rel_to_path):
                path = disk_rel_to_path[rel_path]
                try:
                    sha = compute_file_sha256(resolve_kb_path(path, kb_dir))
                except (OSError, UnsafeIngestPathError) as exc:
                    reason = sanitize_ingest_message(str(exc) or exc.__class__.__name__, kb_dir, path)
                    logger.warning("Skipping unreadable file %s: %s", rel_path, reason)
                    skipped.append(SkippedFile(rel_path=rel_path, reason=reason))
                    continue

                prev_sha = existing_docs.get(rel_path)

                if not model_changed and prev_sha == sha:
                    unchanged += 1
                    doc_row = conn.execute(
                        "SELECT rel_path, abs_path, sha256, mtime, file_type, tags_json, chunk_count, indexed_at "
                        "FROM documents WHERE rel_path = ?",
                        (rel_path,),
                    ).fetchone()
                    if doc_row is not None:
                        new_doc_rows.append(
                            (
                                doc_row["rel_path"],
                                doc_row["abs_path"],
                                doc_row["sha256"],
                                float(doc_row["mtime"]),
                                doc_row["file_type"],
                                doc_row["tags_json"],
                                int(doc_row["chunk_count"]),
                                doc_row["indexed_at"],
                            )
                        )
                    for chunk, vec in existing_chunks_by_rel.get(rel_path, ()):
                        idx = len(final_chunks)
                        final_chunks.append((rel_path, chunk))
                        final_vectors.append(vec)
                        if embedding_provider is not None and vec is None:
                            chunks_to_embed_indices.append(idx)
                            texts_to_embed.append(
                                f"{chunk.heading_path}\n\n{chunk.text}" if include_heading else chunk.text
                            )
                    continue

                try:
                    doc = ingest_file(
                        path,
                        kb_dir=kb_dir,
                        max_chunk_chars=max_chunk_chars,
                        overlap_chars=overlap_chars,
                    )
                except Exception as exc:
                    reason = sanitize_ingest_message(str(exc) or exc.__class__.__name__, kb_dir, path)
                    logger.warning("Skipping corrupt or unreadable file %s: %s", rel_path, reason)
                    skipped.append(SkippedFile(rel_path=rel_path, reason=reason))
                    continue

                if doc.encoding_warning:
                    encoding_warnings.append(EncodingWarning(rel_path=rel_path, warning=doc.encoding_warning))
                if prev_sha is None:
                    added += 1
                else:
                    updated += 1

                new_doc_rows.append(
                    (
                        doc.rel_path,
                        str(doc.abs_path),
                        doc.sha256,
                        doc.mtime,
                        doc.file_type,
                        json.dumps(list(doc.tags)),
                        len(doc.chunks),
                        now_iso,
                    )
                )
                for chunk in doc.chunks:
                    idx = len(final_chunks)
                    final_chunks.append((rel_path, chunk))
                    final_vectors.append(None)
                    if embedding_provider is not None:
                        chunks_to_embed_indices.append(idx)
                        texts_to_embed.append(
                            f"{chunk.heading_path}\n\n{chunk.text}" if include_heading else chunk.text
                        )

            embedded_count = 0
            if embedding_provider is not None and texts_to_embed:
                new_vecs = embedding_provider.embed(texts_to_embed).astype(np.float32)
                embedded_count = len(texts_to_embed)
                for slot, vec in zip(chunks_to_embed_indices, new_vecs, strict=True):
                    final_vectors[slot] = vec

            conn.execute("DELETE FROM documents")
            conn.execute("DELETE FROM chunks")
            conn.executemany(
                "INSERT INTO documents (rel_path, abs_path, sha256, mtime, file_type, tags_json, chunk_count, indexed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                new_doc_rows,
            )

            seen_ids: dict[str, int] = {}
            chunk_rows = []
            for pos, (rel_path, c) in enumerate(final_chunks):
                cid = c.chunk_id
                if cid in seen_ids:
                    seen_ids[cid] += 1
                    cid = f"{cid}-dup{seen_ids[cid]}"
                else:
                    seen_ids[cid] = 0
                chunk_rows.append(
                    (
                        pos,
                        cid,
                        rel_path,
                        c.source,
                        c.heading,
                        c.heading_path,
                        c.text,
                        c.start_line,
                        c.end_line,
                        c.file_type,
                        json.dumps(list(c.tags)),
                        c.page,
                        c.content_hash,
                    )
                )
            conn.executemany(
                "INSERT INTO chunks (pos, chunk_id, rel_path, source, heading, heading_path, text, "
                "start_line, end_line, file_type, tags_json, page, content_hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                chunk_rows,
            )

            meta_updates = {
                "kb_dir": str(kb_dir),
                "embedding_model_id": embedding_model_id,
                "embedding_dim": str(target_dim),
                "updated_at": now_iso,
                "total_chunks": str(len(final_chunks)),
                "total_files": str(len(new_doc_rows)),
                "skipped_files_json": json.dumps(
                    [{"rel_path": s.rel_path, "reason": s.reason} for s in skipped]
                ),
                "encoding_warnings_json": json.dumps(
                    [{"rel_path": w.rel_path, "warning": w.warning} for w in encoding_warnings]
                ),
            }
            conn.executemany(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                list(meta_updates.items()),
            )
            conn.commit()

        if embedding_provider is not None:
            if final_chunks:
                mat = np.vstack([v for v in final_vectors if v is not None]).astype(np.float32)
            else:
                mat = np.zeros((0, target_dim), dtype=np.float32)
            tmp_path = self.index_dir / "vectors.tmp.npy"
            np.save(tmp_path, mat)
            tmp_path.replace(self.vectors_path)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return SyncStats(
            added_files=added,
            updated_files=updated,
            unchanged_files=unchanged,
            removed_files=removed,
            total_files=len(new_doc_rows),
            total_chunks=len(final_chunks),
            embedded_chunks=embedded_count,
            elapsed_ms=elapsed_ms,
            rebuilt_all=model_changed,
            skipped_files=tuple(skipped),
            encoding_warnings=tuple(encoding_warnings),
        )

    def load_index(self, *, embedding_provider: EmbeddingProvider | None = None) -> ChunkIndex:
        """Load persisted chunks and vectors into an in-memory ChunkIndex."""
        if not self.exists():
            return ChunkIndex(chunks=[])
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM chunks ORDER BY pos").fetchall()
        chunks = [
            Chunk(
                chunk_id=r["chunk_id"],
                source=r["source"],
                heading=r["heading"],
                heading_path=r["heading_path"],
                text=r["text"],
                start_line=int(r["start_line"]),
                end_line=int(r["end_line"]),
                file_type=r["file_type"],
                tags=tuple(json.loads(r["tags_json"])),
                page=int(r["page"]) if r["page"] is not None else None,
                content_hash=r["content_hash"],
                rel_path=r["rel_path"],
            )
            for r in rows
        ]
        vectors: NDArray[np.float64] | None = None
        if self.vectors_path.is_file():
            loaded = np.load(self.vectors_path)
            if len(loaded) == len(chunks):
                vectors = loaded.astype(np.float64)
        return ChunkIndex(chunks=chunks, vectors=vectors, embedding_provider=embedding_provider)
