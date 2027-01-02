---
title: Distributed Systems Core Concepts
tags: [systems, distributed]
---

# Distributed Systems

## Raft Consensus Protocol

Raft achieves fault-tolerant replicated state machines by decomposing consensus into leader election, log replication, and safety. Time is divided into monotonically increasing terms; each term begins with an election where a candidate must obtain votes from a majority quorum to become leader. All client writes flow through the leader, which appends entries to its log and replicates them via AppendEntries RPCs; an entry is committed once stored on a majority of servers.

## Consistent Hashing and Virtual Nodes

Consistent hashing maps both storage nodes and data keys onto a logical hash ring (0 to 2^32 - 1), assigning each key to the first node encountered clockwise. When a node joins or leaves, only K/N keys need to be remapped on average rather than reshuffling the entire keyspace. Virtual nodes (vnodes) place multiple tokens per physical machine around the ring to smooth out load variance and accommodate heterogeneous hardware capacities.

## CAP Theorem and PACELC Trade-offs

The CAP theorem states that during a network partition (P), a distributed data store must choose between linearizable consistency (C) and availability (A). PACELC extends this by noting that even in the absence of partitions (E), systems still trade off latency (L) against consistency (C)—for example, waiting for synchronous cross-region quorum acknowledgments increases tail latency compared to asynchronous replication.

## Write-Ahead Logging and Idempotency

Write-Ahead Logging (WAL) guarantees durability and crash recovery by sequentially appending every mutation to an append-only disk log before updating in-memory B-tree pages. To make network retries safe against duplicate side effects, distributed APIs attach client-generated idempotency keys stored alongside transaction outcomes, ensuring retried requests return the original result without double-charging or duplicating records.
