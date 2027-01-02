# Rag-Second-Brain

A **local-first, hybrid Retrieval-Augmented Generation (RAG) personal knowledge engine** built for querying Markdown, PDF, and plain-text study notes with grounded inline citations, explicit abstention, and zero mandatory API keys.

## Why This Exists

Personal study notes quickly scatter across Markdown files, course PDFs, and bilingual (English + Chinese) technical summaries. `Rag-Second-Brain` turns a local folder of notes into a fast, private, verifiable second brain:

- **100% local by default** — runs on a laptop CPU via ONNX Runtime (`fastembed`) + SQLite + NumPy, with zero paid API keys required.
- **Pluggable generation** — ships with a deterministic local extractive grounded synthesizer out of the box, plus optional configuration for **Ollama** (`OLLAMA_MODEL`) and **OpenAI-compatible APIs** (`OPENAI_API_KEY`).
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

The recorded results are in [eval/benchmark_results.json](eval/benchmark_results.json). The evaluation builds a separate in-memory index and uses the local extractive backend for answers; it does not evaluate Ollama or OpenAI-compatible generation. To run it again and save a separate result file:

```bash
rag eval --kb-dir sample_corpus --dataset eval/benchmark_dataset.json --json-out /tmp/rag-eval.json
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
- Cross-encoder reranking (`--rerank`) is opt-in because CPU cross-attention adds ~550 ms p50 latency and the lightweight English MiniLM reranker is best suited to English-heavy corpora (the web API can use another reranker through `RAG_RERANK_MODEL`, such as `BAAI/bge-reranker-v2-m3-int8`; CLI queries use the default cross-encoder).

### Incremental Indexing Performance (`PersistentIndexStore`)

These timings are from a separate run of the persistent index.

| Operation | Files | Newly Embedded Chunks | Wall Time |
| --- | ---: | ---: | ---: |
| Cold full build (`bge-small-en-v1.5`) | 8 | 36 | **1,093.7 ms** |
| Warm no-op sync (SHA-256 unchanged) | 8 | 0 | **7.4 ms** (148× faster) |
| Incremental 1-file edit | 8 (1 modified) | 6 | **180.5 ms** (6× faster) |

---

## Quickstart

Requires **Python ≥ 3.10**. Run the commands from the repository root.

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
| `rag index --kb-dir <dir> [--force] [--max-chunk-chars 1800]` | Incrementally sync `.md`, `.pdf` and `.txt` files into `.rag_index/` (SQLite + NumPy). `--force` rebuilds the whole index. |
| `rag search "<query>" [--mode hybrid / dense / bm25] [--top-k 5] [--rerank] [filters]` | Inspect retrieved chunks, scores and the retrieval channels that found them. |
| `rag ask "<question>" [--llm auto / local / ollama / openai] [--language en / zh] [--dry-run] [filters]` | Retrieve context and answer with inline `[1]` citations. It accepts the same mode, top-k and reranking options as `rag search`. `--dry-run` prints the prompt without generating an answer. |
| `rag stats [--index-dir <dir>]` | Display persistent index metadata, embedding model and indexed documents. |
| `rag eval --kb-dir sample_corpus --dataset eval/benchmark_dataset.json [--json-out <file>]` | Run the 32-question comparative benchmark. Accepts `--embedding-model` and `--top-k`. |
| `rag serve --kb-dir <dir> [--host 127.0.0.1] [--port 8000]` | Start the Web UI and FastAPI API. |

Run `rag <command> --help` for every option.

- `index`, `search`, `ask` and `serve` accept `--kb-dir`, `--index-dir`, `--embedding-provider fastembed|hash|openai` and `--embedding-model`. The default knowledge base is `knowledge_base/` when that directory exists, otherwise `sample_corpus/`. The default index is `.rag_index/` in the current directory.
- All commands share one index by default. Use a separate `--index-dir` for each knowledge base, and pass the same directory to every command for that collection.
- `search`, `ask` and `serve` create the index if it does not exist. After adding, editing or deleting files, run `rag index` again or click **Sync Index** in the Web UI. Changing the embedding model rebuilds the index on the next sync.
- `search` and `ask` filters: `--source <substring>`, and repeatable `--file-type` (`md`, `pdf`, `txt`) and `--tag` options. Tags come from Markdown YAML frontmatter, for example `tags: [algorithms, cs]`.
- `--rerank` enables the cross-encoder; `--rerank-backend lexical` selects lexical reranking instead.

Example with your own notes:

```bash
rag index --kb-dir ~/notes --index-dir ~/.rag-notes \
  --embedding-model sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
rag search "database indexes" --kb-dir ~/notes --index-dir ~/.rag-notes \
  --embedding-model sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 \
  --file-type pdf --top-k 3
```

`rag` commands do not read the embedding selection from environment variables; pass it on the command line.

### Legacy CLI

`rag-ask --question "..."` remains available. It builds a temporary in-memory index with hashed embeddings, combines it with BM25 by default, and requires an OpenAI-compatible API key unless `--dry-run` is used. Use `rag ask` for the current pipeline.

## Web UI and API

```bash
rag serve --kb-dir sample_corpus
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The page shows document and chunk counts and the embedding model. **Sync Index** picks up changes in the knowledge base. You can choose hybrid, dense or BM25 retrieval, return 3, 5 or 8 passages, enable cross-encoder reranking, and filter by file type and tag. A question containing Chinese characters is answered in Chinese; otherwise the answer is in English. The answer appears beside a numbered list of retrieved passages, with labels showing the generation backend, citation status and latency.

| API endpoint | Purpose |
| --- | --- |
| `GET /api/health` | Index chunk count and embedding model |
| `GET /api/stats` | Indexed documents, file types and tags |
| `POST /api/ingest` | Sync the knowledge base; body `{"force_rebuild": false}`, or `true` to rebuild |
| `POST /api/query` | Answer a question. Required field: `question`. Optional fields include `mode`, `top_k` (1–20), `enable_rerank`, `language`, `llm_backend`, `source_contains`, `file_types`, `tags` and `heading_contains`. |

Interactive API documentation is available at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs). The server listens on localhost by default and has no authentication layer.

## Configuration

Put generation settings in `.env` or export them in the shell. Existing shell variables take precedence over `.env`.

| Variable | Default | Description |
| --- | --- | --- |
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` | `""` / SDK default | Optional OpenAI-compatible API key and endpoint |
| `OPENAI_MODEL` | `gpt-4o-mini` | Model for OpenAI-compatible generation |
| `OPENAI_TEMPERATURE` / `OPENAI_MAX_TOKENS` / `OPENAI_TIMEOUT` | `0.2` / `1024` / `60` | Generation temperature, output limit and timeout in seconds |
| `OLLAMA_HOST` / `OLLAMA_MODEL` | `http://localhost:11434` / `""` | Local Ollama endpoint and model, for example `qwen2.5:7b` |
| `RAG_CHUNK_OVERLAP_CHARS` | `200` | Character overlap between chunks |
| `RAG_MAX_CHUNK_CHARS` | `1800` | Chunk size when the server syncs the index or a query creates the first index. `rag index` uses its own `--max-chunk-chars` option. |
| `RAG_RERANK_MODEL` / `RAG_RERANK_BACKEND` | `Xenova/ms-marco-MiniLM-L-6-v2` / `cross-encoder` | Reranker used by the web API; the backend is `cross-encoder` or `lexical` |
| `RAG_FUSION_K` / `RAG_RRF_K` | `20` / `60` | Fusion parameters used by the web API |

`rag` retrieval and embedding defaults are set by command-line flags. The unified CLI and the web API do not use `RAG_LLM_BACKEND`, `RAG_RETRIEVER_MODE`, `RAG_ENABLE_RERANK` or `RAG_INDEX_DIR` to change those defaults. Choose the answering backend with `--llm` or the API's `llm_backend` field.

With `auto`, generation uses an OpenAI-compatible API when `OPENAI_API_KEY` is set, then Ollama when `OLLAMA_MODEL` is set, and otherwise the local extractive method. To keep answers local even when a key is present, use `rag ask "..." --llm local`. Using a remote embedding provider or a remote generation API sends the relevant document or question content to that service.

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
├── ui/            # Single-file responsive dark-mode Web UI with filters and retrieved sources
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

Earlier design notes are in [ARCHITECTURE_AUDIT.md](ARCHITECTURE_AUDIT.md).

## Author

Designed and built by Chichi Zhang.
