# Rag-Second-Brain

Local-first bilingual (English & 中文) hybrid RAG over Markdown, PDF, and plain-text notes — zero API keys required.

Index your personal notes once with incremental SHA-256 diffing, search them with BM25 + multilingual ONNX neural embeddings + Reciprocal Rank Fusion (RRF), and read grounded answers with clickable citations, relative file paths, line numbers or PDF pages, and calibrated abstention.

---

## Key Capabilities

- **True Bilingual & Cross-Lingual Q&A (EN ↔ 中文)**: Defaults to `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` via ONNX Runtime (`fastembed`) plus CJK unigram/bigram BM25 and semantic sentence-level grounding — ask in English over Chinese notes or in Chinese over English PDFs.
- **Honest Grounding & Calibrated Abstention**: Local extractive synthesizer filters out unrelated passages, strips raw Markdown/HTML, reports calibrated evidence strength (`High` / `Medium` / `Low`), and explicitly abstains when notes do not support an answer.
- **Resilient Incremental Indexing**: SQLite + NumPy (`index.db` + `vectors.npy`) with SHA-256 content hashing. Only new or modified files are re-embedded; corrupt or unreadable PDFs are skipped with a clear warning instead of crashing the index.
- **Accessible Web UI & Fast CLI**:
  - Web UI with bilingual sample prompts, disk-staleness banner, clickable keyboard-focusable citations, full source note viewer, recent query history, shareable `?q=` links, and a live Benchmark modal.
  - Unified `rag` CLI (`index`, `search`, `ask`, `chat`, `stats`, `eval`, `serve`) with clean error messages and an interactive `rag chat` session that keeps the model warm in memory.
- **Pluggable LLM Backends**: Works 100% offline with the built-in local extractive synthesizer (`--llm local`), or connects to local Ollama (`--llm ollama`) or any OpenAI-compatible endpoint (`--llm openai`).

---

## Quickstart (30 Seconds, Zero API Keys)

Requires Python 3.10+.

```bash
git clone https://github.com/chichizhang0510/Rag-Second-Brain.git
cd Rag-Second-Brain

python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Launch the Web UI (automatically indexes the bundled bilingual sample_corpus)
rag serve
```

Open **http://127.0.0.1:8000** in your browser. Click any sample question (English, Chinese, cross-lingual, or unanswerable) to explore grounded answers, clickable citations, and the full note viewer.

> **First run note**: On the very first run, `fastembed` downloads the multilingual ONNX model (~220 MB) once into the local cache. Subsequent runs load directly from cache in ~1 second.

---

## CLI Usage

All CLI commands default to `sample_corpus/` (if present) and respect `RAG_EMBEDDING_PROVIDER`, `RAG_EMBEDDING_MODEL`, and `RAG_INDEX_DIR` environment variables.

```bash
# Incrementally index your own notes folder
rag index --kb-dir /path/to/your/notes --index-dir .rag_index

# Ask a single question (English, Chinese, or cross-lingual)
rag ask "How does Raft elect a leader?"
rag ask "KV Cache 是如何加速 Transformer 推理的？"
rag ask "How does FlashAttention avoid writing the attention matrix to HBM?"

# Start an interactive chat session (keeps model loaded for fast follow-ups)
rag chat --kb-dir sample_corpus

# Debug raw retrieval with metadata filters
rag search "OAuth 2.0 PKCE" --mode hybrid --file-type pdf --top-k 5

# Inspect index metadata and indexed documents
rag stats --index-dir .rag_index

# Start the Web UI on your own notes folder
rag serve --kb-dir /path/to/your/notes --port 8000
```

| Command | Purpose |
| :--- | :--- |
| `rag index` | Incrementally ingest `.md`, `.pdf`, and `.txt` files (skips corrupt files cleanly) |
| `rag ask "<question>"` | Retrieve top chunks and generate a cited answer (or abstain) |
| `rag chat` | Interactive REPL keeping embeddings & index warm in memory (`:sync`, `:quit`) |
| `rag search "<query>"` | Inspect ranked chunks, channels (`bm25+dense`), paths, and line/page numbers |
| `rag stats` | Show index metadata, embedding model, and indexed files |
| `rag eval` | Run the 38-question benchmark comparing BM25, Hash-Hybrid, Dense, Hybrid, and Rerank |
| `rag serve` | Launch the FastAPI backend and accessible Web UI |

---

## Evaluation Benchmark (38 Questions)

Measured on the bundled 8-document bilingual `sample_corpus/` (7 Markdown files + 1 PDF) across English, Chinese, **cross-lingual (EN ↔ 中文)**, metadata-filtered PDF, and unanswerable queries using `rag eval --kb-dir sample_corpus --dataset eval/benchmark_dataset.json`:

| Configuration | R@1 | R@3 | R@5 | MRR | nDCG@5 | Cite Prec | Abst Acc | Cross-Lingual | p50 ms |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `bm25` | 0.859 | 0.947 | 0.947 | 0.917 | 0.911 | 1.000 | 1.000 | 0.333 | 3.7 |
| `hash-hybrid` (baseline) | 0.794 | 0.859 | 0.859 | 0.833 | 0.836 | 1.000 | 1.000 | 0.167 | 4.4 |
| `dense-multilingual` | 0.859 | 0.918 | 0.976 | 0.922 | 0.922 | 1.000 | 1.000 | **1.000** | 337.5 |
| `hybrid-multilingual` *(default)* | **0.918** | **0.947** | **0.976** | **0.962** | **0.952** | **1.000** | **1.000** | **1.000** | 172.6 |
| `hybrid-multilingual+rerank` | 0.888 | 0.918 | 0.976 | 0.936 | 0.932 | 1.000 | 1.000 | **1.000** | 462.7 |

*p50 latency includes end-to-end retrieval + semantic extractive grounding on CPU. Pure retrieval p50 for `hybrid-multilingual` is ~8.6 ms.*

---

## Optional LLM Backends

By default, Rag-Second-Brain uses the built-in local extractive synthesizer (`--llm local`), requiring zero external services or keys.

- **Local Ollama**:
  ```bash
  export OLLAMA_MODEL=qwen2.5:7b
  rag ask "Summarize Raft leader election" --llm ollama
  ```
- **OpenAI-Compatible API**:
  ```bash
  export OPENAI_API_KEY="your-key"
  rag ask "Summarize Raft leader election" --llm openai
  ```
- **English-Only Lightweight Embeddings** (optional, 67 MB):
  ```bash
  export RAG_EMBEDDING_MODEL="BAAI/bge-small-en-v1.5"
  ```

---

## Project Layout

```text
src/
├── ingest/        # Multi-format loaders (.md frontmatter, .pdf via pypdf, .txt) + SHA-256 + corrupt-file resilience
├── chunking/      # Fence-aware Markdown ATX heading splitter with breadcrumb paths
├── index/         # In-memory ChunkIndex + persistent SQLite & NumPy incremental store + staleness detection
├── embeddings/    # Multilingual ONNX FastEmbedProvider, OpenAIEmbeddingProvider, HashEmbeddingProvider
├── retrieve/      # BM25 (EN + CJK bigrams), Dense cosine, RRF fusion, deduplication, Cross-Encoder rerank
├── augment/       # Citation-ready prompt builder, Markdown/HTML sanitizer, citation verifier, abstention detector
├── llm_client/    # Cross-lingual LocalExtractiveLLM, OllamaChatLLM, OpenAILLMProvider, test fakes
├── evaluation/    # Recall@k, MRR, nDCG@k, Citation Precision, Cross-Lingual, Abstention, Latency harness
├── api/           # FastAPI REST API (/api/query, /api/ingest, /api/stats, /api/source, /api/eval, /api/health)
├── ui/            # Accessible, responsive single-file Web UI with source viewer, history, and benchmark modal
└── cli/           # Unified `rag` CLI + legacy `rag-ask` entrypoint
sample_corpus/     # Bundled 8-document bilingual technical corpus (7 Markdown + 1 PDF)
eval/              # 38-question golden benchmark dataset (incl. EN↔ZH cross-lingual) + JSON results
tests/             # 106 unit & integration tests (pytest + FastAPI TestClient)
```

---

## Development & Quality Checks

```bash
pytest -q                # 106 unit & integration tests
ruff check src tests     # Lint & import hygiene
mypy src                 # Static type checking
```

Earlier design notes are in [ARCHITECTURE_AUDIT.md](ARCHITECTURE_AUDIT.md).

## Author

Designed and built by Chichi Zhang.
