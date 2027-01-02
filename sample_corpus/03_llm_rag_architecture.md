---
title: Production RAG and Retrieval Architecture
tags: [ai, rag]
---

# Modern RAG Architecture

## Hybrid Retrieval and Reciprocal Rank Fusion

Pure dense vector search captures semantic paraphrasing and synonymy well, while sparse BM25 excels at exact lexical matches such as error codes, acronyms, and proper nouns. Hybrid retrieval runs both channels independently and merges their ranked lists using Reciprocal Rank Fusion (RRF): score(d) = sum(1 / (k + rank_i(d))), typically with k = 60. Because RRF relies purely on ranks rather than raw score magnitudes, it avoids fragile score-calibration heuristics between cosine similarity and unbounded BM25 scores.

## Bi-Encoder Retrieval vs Cross-Encoder Reranking

Bi-encoders embed queries and passages separately so document vectors can be precomputed and indexed offline for millisecond search, but they cannot perform token-level cross-attention between the query and passage. Cross-encoders concatenate the query and candidate passage into a single transformer input and jointly attend across all tokens, producing much sharper relevance scores. In production pipelines, a fast bi-encoder + BM25 stage retrieves the top 20 candidates and a cross-encoder reranks them down to the final top 5.

## Structure-Aware Chunking and Overlap

Naive fixed-character splitting frequently severs Markdown headings from their explanations or slices code blocks in half. Structure-aware chunking splits along semantic boundaries—such as ATX headings, fenced code blocks, and paragraph breaks—while preserving breadcrumb heading paths in each chunk. When an individual section exceeds the maximum character budget, adding a small sliding-window overlap (10–15%) preserves continuity across boundary sentences.

## Grounded Citations and Abstention

To prevent hallucinations in personal knowledge assistants, generation prompts constrain the model to answer strictly from numbered context blocks and attach inline citations such as [1] and [2] to factual claims. Equally critical is abstention: when the retrieved evidence does not support the user's question, the assistant must explicitly reply that the knowledge base lacks sufficient information rather than fabricating an answer from parametric memory.
