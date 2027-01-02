# Rag-Second-Brain

A **local-first, hybrid Retrieval-Augmented Generation (RAG) personal knowledge engine** built for querying Markdown, PDF, and plain-text study notes with grounded inline citations, explicit abstention, and zero mandatory API keys.

## Why This Exists

Personal study notes quickly scatter across Markdown files, course PDFs, and bilingual (English + Chinese) technical summaries. `Rag-Second-Brain` turns a local folder of notes into a fast, private, verifiable second brain:

- **100% local by default** — runs on a laptop CPU via ONNX Runtime (`fastembed`) + SQLite + NumPy, with zero paid API keys required.
- **Pluggable generation** — ships with a deterministic local extractive grounded synthesizer out of the box, plus one-env-var support for **Ollama** (`OLLAMA_MODEL`) and **OpenAI-compatible APIs** (`OPENAI_API_KEY`).
- **Measured, not guessed** — ships with a 32-question golden benchmark (English, Chinese, PDF, metadata-filtered, and unanswerable abstention queries) comparing sparse, hashed-BoW, dense, hybrid RRF, and cross-encoder reranking.

---

## Architecture

```mermaid
flowchart LR
    subgraph Ingest["1. Multi-Format Incremental Ingest"]
        A["Markdown (.md)<br/>YAML Frontmatter + ATX Headings<br/>Fence-Aware Splitter"] --> D["SHA-256 Content Diff"]
        B["PDF (.pdf)<br/>Page & Paragraph Chunker"] --> D
        C["Plain Text (.txt)"] --> D
    end

    subgraph Index["2. Persistent Local Index (.rag_index/)"]
        D -->|"Changed files only"| E["ONNX Neural Embeddings<br/>fastembed (bge-small-en-v1.5 /<br/>multilingual-MiniLM)"]
        D --> F["SQLite (index.db)<br/>Docs, Chunks & Metadata"]
        E --> G["NumPy Float32 Matrix<br/>(vectors.npy)"]
    end

    subgraph Retrieve["3. Hybrid Retrieval + Rerank"]
        Q["User Query + Filters<br/>(file_type, tag, source)"] --> H["Metadata Pre-Filter"]
        H --> I["BM25Okapi<br/>EN + CJK Unigram/Bigram"]
        H --> J["Dense Cosine Search"]
        I --> K["Reciprocal Rank Fusion<br/>(RRF, k=60)"]
        J --> K
        K -->|"Optional --rerank"| L["ONNX Cross-Encoder<br/>(ms-marco-MiniLM-L-6-v2)"]
    end

    subgraph Generate["4. Grounded Generation & UI"]
        L --> M["Grounded Prompt Builder<br/>[1], [2] Source Blocks"]
        K --> M
        M --> N["Pluggable LLM<br/>Local Extractive / Ollama / OpenAI"]
        N --> O["Citation Verifier &<br/>Abstention Detector"]
        O --> P["CLI (rag) & FastAPI Web UI"]
    end
```

---

## Evaluation Benchmark (Real Runs)

Measured on the bundled 8-document `sample_corpus/` (7 Markdown notes with YAML frontmatter + 1 multi-page PDF, 36 chunks) against the 32-question golden benchmark in `eval/benchmark_dataset.json` (14 conceptual paraphrase queries, 8 exact technical queries, 4 bilingual Chinese+English queries, 2 PDF + metadata-filtered queries, and 4 unanswerable abstention queries).

Reproduce locally with:

```bash
rag eval --kb-dir sample_corpus --dataset eval/benchmark_dataset.json
```

| Configuration | R@1 | R@3 | R@5 | MRR | nDCG@5 | Citation Precision | Abstention Acc | Index (ms) | Query p50 (ms) | Query p95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `bm25` (EN + CJK bigram) | 0.936 | 0.936 | 0.936 | 0.964 | 0.941 | 1.000 | 1.000 | 11.2 | 2.3 | 2.4 |
| `hash-hybrid` (feature-hashing baseline) | 0.893 | 0.936 | 0.936 | 0.923 | 0.921 | 1.000 | 1.000 | 11.2 | 2.4 | 2.7 |
| `dense-bge` (`BAAI/bge-small-en-v1.5`) | 0.864 | 0.936 | **0.979** | 0.924 | 0.923 | 1.000 | 1.000 | 2210.4 | 9.3 | 24.1 |
| **`hybrid-bge` (BM25 + BGE + RRF)** | **0.936** | **0.971** | 0.971 | **0.982** | **0.963** | **1.000** | **1.000** | 2210.4 | **10.5** | **39.9** |
| `hybrid-bge+rerank` (+ MiniLM Cross-Encoder) | 0.936 | 0.971 | 0.971 | 0.976 | 0.959 | 1.000 | 1.000 | 2210.4 | 558.5 | 925.3 |

**Key Takeaways:**
- Replacing the hashed bag-of-words baseline (`hash-hybrid`) with real ONNX neural embeddings (`hybrid-bge`) improves **Recall@1 by +4.3 pts**, **Recall@3 by +3.5 pts**, **MRR by +5.9 pts**, and **nDCG@5 by +4.2 pts**, while keeping median query latency at **10.5 ms** on CPU.
- Cross-encoder reranking (`--rerank`) is opt-in because CPU cross-attention adds ~550 ms p50 latency and the lightweight English MiniLM reranker is best suited to English-heavy corpora (for bilingual reranking, configure `RAG_RERANK_MODEL=BAAI/bge-reranker-v2-m3-int8`).

### Incremental Indexing Performance (`PersistentIndexStore`)

| Operation | Files | Newly Embedded Chunks | Wall Time |
| --- | ---: | ---: | ---: |
| Cold full build (`bge-small-en-v1.5`) | 8 | 36 | **1,093.7 ms** |
| Warm no-op sync (SHA-256 unchanged) | 8 | 0 | **7.4 ms** (148× faster) |
| Incremental 1-file edit | 8 (1 modified) | 6 | **180.5 ms** (6× faster) |

---

## Quickstart

Requires **Python ≥ 3.10**.

```bash
# 1. Install
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# 2. Index the bundled sample corpus (or pass --kb-dir /path/to/your/notes)
rag index --kb-dir sample_corpus

# 3. Ask a question locally (zero API keys required)
rag ask "How does Raft elect a leader and commit writes?" --kb-dir sample_corpus

# 4. Launch the interactive Web UI + FastAPI server at http://127.0.0.1:8000
rag serve --kb-dir sample_corpus
```

---

## CLI Reference

| Command | Purpose |
| --- | --- |
| `rag index --kb-dir <dir>` | Incrementally sync `.md`, `.pdf`, and `.txt` files into `.rag_index/` (SQLite + NumPy). |
| `rag search "<query>" [--mode hybrid|dense|bm25] [--rerank] [--file-type pdf] [--tag systems]` | Inspect top-k retrieved chunks, scores, and provenance channels (`bm25+dense`). |
| `rag ask "<question>" [--llm auto|local|ollama|openai] [--language en|zh]` | Retrieve context and synthesize a grounded answer with inline `[1]` citations. |
| `rag stats` | Display persistent index metadata, embedding model, and indexed documents. |
| `rag eval --kb-dir sample_corpus --dataset eval/benchmark_dataset.json` | Run the 32-question comparative retrieval & faithfulness benchmark. |
| `rag serve --kb-dir <dir> --port 8000` | Start the FastAPI REST API (`/api/query`, `/api/ingest`, `/api/stats`, `/api/health`) and Web UI (`/`). |

Legacy compatibility entrypoint `rag-ask` is also preserved.

---

## Configuration (Environment Variables)

All settings are typed in `src/config/settings.py` and can be set via `.env` or shell environment:

| Variable | Default | Description |
| --- | --- | --- |
| `RAG_EMBEDDING_PROVIDER` | `fastembed` | `fastembed` (local ONNX), `openai`, or `hash` (offline test baseline). |
| `RAG_EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | Use `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` for heavy Chinese+English corpora. |
| `RAG_RETRIEVER_MODE` | `hybrid` | `hybrid` (BM25 + Dense + RRF), `dense`, or `bm25`. |
| `RAG_ENABLE_RERANK` | `false` | Enable optional ONNX Cross-Encoder reranking. |
| `RAG_RERANK_MODEL` | `Xenova/ms-marco-MiniLM-L-6-v2` | Cross-encoder model (`BAAI/bge-reranker-base` or `BAAI/bge-reranker-v2-m3-int8` also supported). |
| `RAG_LLM_BACKEND` | `auto` | `auto` (OpenAI → Ollama → Local Extractive), `local`, `ollama`, or `openai`. |
| `OLLAMA_HOST` / `OLLAMA_MODEL` | `http://localhost:11434` / `""` | Local Ollama endpoint and model (e.g. `qwen2.5:7b`, `llama3.2`). |
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` | `""` / `None` | Optional OpenAI-compatible API endpoint and key. |

---

## Project Layout

```text
src/
├── ingest/        # Multi-format loaders (.md frontmatter, .pdf via pypdf, .txt) + SHA-256 hashing
├── chunking/      # Fence-aware Markdown ATX heading splitter with breadcrumb paths
├── index/         # In-memory ChunkIndex + persistent SQLite & NumPy incremental store
├── embeddings/    # ONNX FastEmbedProvider, OpenAIEmbeddingProvider, HashEmbeddingProvider
├── retrieve/      # BM25 (EN + CJK bigrams), Dense cosine, RRF fusion, Metadata filters, Cross-Encoder
├── augment/       # Citation-ready prompt builder, citation verifier, abstention detector
├── llm_client/    # LocalExtractiveLLM, OllamaChatLLM, OpenAILLMProvider, test fakes
├── evaluation/    # Recall@k, MRR, nDCG@k, Citation Precision, Abstention, Latency harness
├── api/           # FastAPI REST API (/api/query, /api/ingest, /api/stats, /api/health)
├── ui/            # Single-file responsive dark-mode Web UI with clickable inline citations
└── cli/           # Unified `rag` CLI + legacy `rag-ask` entrypoint
sample_corpus/     # Bundled 8-document technical corpus (7 Markdown + 1 PDF)
eval/              # 32-question golden benchmark dataset + JSON results
tests/             # 95 unit & integration tests (pytest + FastAPI TestClient)
```

---

## Development & Quality Checks

```bash
pytest -q                # 95 unit & integration tests
ruff check src tests     # Lint & import hygiene
mypy src                 # Static type checking
```
