---
title: Database Storage Engines and Indexing
tags: [systems, databases]
---

# Database Internals

## B+ Trees vs LSM-Trees

B+ trees store sorted keys in fixed-size disk pages (typically 8–16 KB) with internal routing nodes and linked leaf pages, offering predictable O(log N) point lookups and fast range scans at the cost of random write amplification. Log-Structured Merge-Trees (LSM-Trees), used by RocksDB and Cassandra, buffer writes sequentially in an in-memory MemTable and flush immutable Sorted String Tables (SSTables) to disk, trading background compaction and read amplification (mitigated by Bloom filters) for very high write throughput.

## MVCC and Transaction Isolation Levels

Multi-Version Concurrency Control (MVCC) retains multiple timestamped row versions so readers do not block writers and writers do not block readers. Snapshot Isolation gives each transaction a consistent view as of its start timestamp, preventing dirty reads and non-repeatable reads, though write skew anomalies remain possible unless Serializable Snapshot Isolation (SSI) detects dangerous read-write dependency cycles.

## Covering Indexes and Query Optimization

A covering index contains every column referenced by a query's SELECT, WHERE, and ORDER BY clauses, allowing the database engine to satisfy the request via an index-only scan without fetching full heap tuples from the main table. Composite B+ tree indexes follow the leftmost prefix rule: an index on (user_id, created_at) accelerates lookups by user_id or (user_id, created_at) but not by created_at alone.
