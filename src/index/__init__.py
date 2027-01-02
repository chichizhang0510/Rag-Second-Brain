"""Indexing utilities: in-memory ChunkIndex, legacy PersistentIndexStore, and SQLiteHybridIndexStore."""

from src.index.corpus import ChunkIndex
from src.index.hybrid_store import (
    HYBRID_SCHEMA_VERSION,
    RetrievedCandidate,
    SQLiteHybridIndexStore,
    tokenize_for_fts5,
)
from src.index.store import (
    DocumentSummary,
    PersistentIndexStore,
    StalenessReport,
    SyncStats,
)

__all__ = [
    "ChunkIndex",
    "DocumentSummary",
    "HYBRID_SCHEMA_VERSION",
    "PersistentIndexStore",
    "RetrievedCandidate",
    "SQLiteHybridIndexStore",
    "StalenessReport",
    "SyncStats",
    "tokenize_for_fts5",
]
