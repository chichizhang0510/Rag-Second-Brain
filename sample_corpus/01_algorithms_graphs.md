---
title: Graph Algorithms and Dynamic Programming Notes
tags: [algorithms, cs]
---

# Graph Algorithms and Dynamic Programming

## Topological Sort and DAG Ordering

Topological sorting produces a linear ordering of vertices in a Directed Acyclic Graph (DAG) such that for every directed edge u -> v, vertex u appears before vertex v. Kahn's algorithm implements topological sort using a queue of zero-indegree nodes, repeatedly peeling off sources and decrementing neighbor indegrees in O(V + E) time. If the output contains fewer than V vertices, the graph contains a cycle and no valid ordering exists.

## Shortest Paths: Dijkstra vs Bellman-Ford

Dijkstra's algorithm finds single-source shortest paths in graphs with non-negative edge weights using a binary min-heap in O((V + E) log V) time. Because it greedily finalizes the closest unsettled vertex, negative edge weights can invalidate already settled distances. Bellman-Ford relaxes all E edges V - 1 times in O(V * E) time, handles negative edge weights cleanly, and detects negative-weight cycles on a V-th relaxation pass.

## Minimum Spanning Trees: Prim and Kruskal

A Minimum Spanning Tree (MST) connects all vertices of a weighted undirected graph with minimum total edge weight and no cycles. Kruskal's algorithm sorts edges by weight and greedily adds an edge if it connects two distinct components, tracked via Disjoint Set Union (Union-Find) with path compression and union by rank. Prim's algorithm grows a single tree from a starting vertex by repeatedly picking the cheapest crossing edge via a priority queue.

## Dynamic Programming and Memoization

Dynamic programming solves optimization problems exhibiting optimal substructure and overlapping subproblems. Top-down memoization caches recursive call results in a hash map or array so each subproblem state is computed at most once—reducing naive exponential O(2^n) Fibonacci recursion to linear O(n) time. Bottom-up tabulation fills states iteratively in topological dependency order, eliminating recursion stack overhead and enabling space compression to O(1) when only the previous two states are needed.
