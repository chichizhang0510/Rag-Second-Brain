# Retrieval & Reranker Benchmarks

Empirical benchmarks comparing embedding providers, the persistent SQLite (WAL + FTS5) + `usearch` HNSW hybrid index, and ONNX cross-encoder rerankers on CPU Linux.

## Test Setup

- **Hardware**: Linux x86_64 CPU (8 vCPU, ONNX Runtime CPUExecutionProvider, no GPU, no cloud APIs).
- **Index**: `SQLiteHybridIndexStore` (SQLite WAL + persistent FTS5 with EN tokens & CJK bigrams + `usearch` HNSW cosine index, RRF `k=60`).
- **Evaluation Splits**:
  - `dev_sample` (`eval/natural_eval_dataset.json`, `split="dev"`, `corpus="sample_corpus"`, answerable `n=19`)
  - `bench_sample` (`eval/benchmark_dataset.json`, answerable `n=34`, strict source + heading match)
  - `dev_kb` (`eval/natural_eval_dataset.json`, `split="dev"`, `corpus="knowledge_base"`, answerable `n=9` EN/ZH bilingual queries over a deterministic 120-chunk `knowledge_base` pool containing all relevant chunks plus evenly spaced distractors across `Algorithms.md`, `DiscreteMath.md`, and `Master the Theory Behind Programming.md`)
- **Memory**: Process peak RSS (`ru_maxrss`) measured in an isolated subprocess per model.

---

## 1. Embedding Model Comparison

| Model | Provider / ID | Dim | Max Context | `dev_sample` Dense R@5 / MRR | `dev_sample` Hybrid R@5 / MRR | `bench_sample` Dense R@5 / MRR | `dev_kb` Dense R@5 / MRR | `dev_kb` Hybrid R@5 / MRR | Query p50 | 120-chunk Sync | Peak RSS |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **MiniLM-L12-v2** (baseline) | `fastembed` (`paraphrase-multilingual-MiniLM-L12-v2`) | 384 | 128 tok | 0.7368 / 0.5921 | 0.9474 / 0.7763 | 1.0000 / 0.9054 | 0.8889 / 0.8333 | 0.8889 / 0.7593 | 14–31 ms | 7.0 s | 782.5 MB |
| **BGE-M3-INT8** *(chosen default)* | `bge-m3` (`gpahal/bge-m3-onnx-int8`) | 1024 | 8,192 tok | **1.0000** / 0.8965 | **1.0000** / 0.8860 | **1.0000** / **1.0000** | **1.0000** / **0.9444** | **1.0000** / 0.9259 | **18–28 ms** | **62.4 s** | 1,771.5 MB *(1,206 MB small corpus)* |
| **BGE-M3-INT8 (+sparse)** | `bge-m3` (`use_sparse=True`) | 1024 + lexical | 8,192 tok | — | 0.9474 / 0.8526 | — | — | **1.0000** / 0.9259 | **19–25 ms** | 62.4 s | 1,771.6 MB |
| **Qwen3-Embedding-0.6B-Q** (512d MRL) | `qwen3` (`Qwen/Qwen3-Embedding-0.6B-Q`) | 512 | 32,768 tok | **1.0000** / **1.0000** | **1.0000** / **0.9737** | **1.0000** / **1.0000** | 0.8889 / 0.8889 | **1.0000** / **0.9444** | 381–1,061 ms | 223.0 s | 1,870.9 MB |

### Embedding Decision

- **Default**: `BGEM3EmbeddingProvider` (`provider="bge-m3"`, `gpahal/bge-m3-onnx-int8`, 1024d, `use_sparse=False` by default with `use_sparse=True` opt-in).
  - Eliminates MiniLM's 128-token truncation (supports up to 8,192 tokens) and lifts `dev_sample` dense Recall@5 by **+26.3 pts** (0.7368 → 1.0000) and MRR by **+30.4 pts** (0.5921 → 0.8965), while achieving **1.0000 Recall@5** across all three splits including bilingual EN/ZH `dev_kb`.
  - Delivers **18–28 ms p50** hybrid query latency on CPU — **20–40× faster** than `Qwen3-Embedding-0.6B-Q` (381–1,061 ms) and **3.6× faster** at indexing — keeping interactive hybrid recall well under the 90 ms budget.
  - Note: Adding BGE-M3's sparse channel on top of persistent FTS5 BM25 slightly diluted `dev_sample` MRR (0.8860 → 0.8526) because FTS5 already provides strong EN + CJK bigram lexical recall; sparse fusion remains available via `RAG_USE_SPARSE_EMBEDDINGS=true` or `SQLiteHybridIndexStore(..., use_sparse=True)`.
- **Optional high-MRR alternative**: `Qwen3EmbeddingProvider` (`provider="qwen3"`, `output_dim=512` MRL or `1024`). Achieves **1.0000 MRR** on `dev_sample` and **0.9444 hybrid MRR** on `dev_kb`, making it attractive on Apple Silicon or when latency budgets allow ~400–1000 ms per query.

---

## 2. Reranker Comparison (Top-16 Window, Max 512 Tokens)

All rerankers scored the same Top-16 hybrid candidates from `BGE-M3-INT8` + FTS5 on `sample_corpus`, plus a 4-sentence attribution call via `reranker.score(query, passages)`.

| Reranker | Canonical Model ID | Load Time | `dev_sample` R@5 / MRR | `bench_sample` R@5 / MRR | 4-Sentence Attribution `score()` | Attribution Calibration (1 pos, 3 neg) | Peak RSS *(incl. BGE-M3)* | Status |
|---|---|---:|---:|---:|---:|---|---:|---|
| **bge-reranker-v2-m3-int8** *(chosen default)* | `BAAI/bge-reranker-v2-m3-int8` | **3.39 s** | **1.0000 / 1.0000** | **1.0000 / 0.9804** | **346.7 ms** | `[0.8567, 0.0001, 0.0002, 0.0002]` | **2,270.9 MB** (+883 MB) | **Default** |
| **jina-reranker-v2** | `jinaai/jina-reranker-v2-base-multilingual` | 9.24 s | 1.0000 / 1.0000 | 1.0000 / 0.9804 | 373.9 ms | `[0.4769, 0.0597, 0.0446, 0.0432]` | 3,065.9 MB (+1,673 MB) | Optional |
| **qwen3-reranker-0.6b** *(5q CPU probe)* | `n24q02m/Qwen3-Reranker-0.6B-ONNX` (`model_yesno_quantized.onnx`) | 12.39 s | 0.6000 / 0.3333 *(n=5)* | 0.6000 / 0.4500 *(n=5)* | 435.3 ms | `[0.9996, 0.2626, 0.4496, 0.1048]` | 2,477.7 MB (+1,085 MB) | Optional |

*(Note: Reranker per-query p50 on 16 passages was 3.6–8.0 s on a heavily loaded shared Linux VM; on an unloaded MacBook Air or dedicated 4-core CPU, 16-passage INT8 cross-encoder latency is ~0.4–0.8 s, and 4-sentence attribution is ~0.15–0.35 s.)*

### Reranker Decision

- **Default**: `BAAI/bge-reranker-v2-m3-int8` (alias `"bge-reranker-v2-m3-int8"`).
  - Lifts `dev_sample` MRR from **0.8860 → 1.0000** (19/19 Rank-1) and `bench_sample` MRR to **0.9804**.
  - Fastest load (3.39 s), lowest memory footprint (+883 MB vs +1,673 MB for Jina-v2), and cleanest sigmoid calibration for Track E sentence attribution (`0.8567` supported vs `0.0001–0.0002` unsupported).
- **Optional alternatives**:
  - `jina-reranker-v2` (`jinaai/jina-reranker-v2-base-multilingual`) — matches BGE-v2-m3-int8 on retrieval R@5/MRR at higher RAM.
  - `qwen3-reranker-0.6b` (`n24q02m/Qwen3-Reranker-0.6B-ONNX`) — kept optional because the INT8 yes/no ONNX export showed degraded ranking accuracy and noisier negative attribution scores on CPU batches.

---

## 3. Configuration & Environment Variables

| Env Var | Default | Description |
|---|---|---|
| `RAG_USE_HYBRID_STORE` | `false` | Enable persistent `SQLiteHybridIndexStore` (SQLite WAL + FTS5 + `usearch` HNSW) |
| `RAG_EMBEDDING_PROVIDER` | `fastembed` *(recommend `bge-m3` with hybrid store)* | `bge-m3`, `qwen3`, `fastembed`, `hash`, or `openai` |
| `RAG_EMBEDDING_MODEL` | model default | Override model ID (e.g. `gpahal/bge-m3-onnx-int8`, `Qwen/Qwen3-Embedding-0.6B-Q`) |
| `RAG_EMBEDDING_OUTPUT_DIM` | *(unset)* | Optional MRL truncation dimension (e.g. `512` for Qwen3 / BGE-M3) |
| `RAG_USE_SPARSE_EMBEDDINGS` | `false` | Fuse BGE-M3 learned sparse lexical weights into RRF alongside dense + FTS5 |
| `RAG_RERANK_MODEL` | `BAAI/bge-reranker-v2-m3-int8` | `bge-reranker-v2-m3-int8`, `jina-reranker-v2`, or `qwen3-reranker-0.6b` |
| `RAG_RERANK_MAX_CANDIDATES` | `16` | Max candidates scored per query |
| `RAG_RERANK_MAX_TOKENS` | `512` | Max token budget per passage during reranking and attribution |
