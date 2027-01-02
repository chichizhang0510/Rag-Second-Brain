# Rag-Second-Brain

Local-first bilingual (English & 中文) hybrid RAG over Markdown, PDF, and plain-text notes — zero API keys required.

Index your personal notes once with incremental SHA-256 diffing, search them with BM25 + multilingual ONNX neural embeddings + Reciprocal Rank Fusion (RRF), and read grounded answers with clickable citations, relative file paths, line numbers or PDF pages, and calibrated abstention.

---

## Key Capabilities

- **True Bilingual & Cross-Lingual Q&A (EN ↔ 中文)**: Defaults to `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` via ONNX Runtime (`fastembed`) plus CJK unigram/bigram BM25 and passage+sentence semantic grounding. Prefers answers in the question's language when same-language evidence exists, and labels cross-lingual answers (`(From Chinese notes)` / `（摘自英文笔记）`) when drawing from the other language.
- **Honest Grounding & Calibrated Abstention**: Local extractive synthesizer scores candidates using passage-level and sentence-level relevance plus retrieval rank and entity grounding, strips Markdown headings/metadata, deduplicates near-duplicate sentences, refuses out-of-corpus and deleted-note queries instead of emitting low-evidence guesses, and computes per-source relevance labels from true query-passage similarity.
- **Resilient Ingestion & PDF Reflow**: SQLite + NumPy (`index.db` + `vectors.npy`) with SHA-256 content hashing. Rejoins hard-wrapped PDF lines (both Latin and CJK) before sentence splitting so answers never emit truncated fragments, silences noisy `pypdf` warnings on corrupt PDFs, detects non-UTF-8 encodings (e.g. CP1252/Latin-1) with warnings instead of inserting replacement characters, and clearly explains empty or unsupported-only folders.
- **Accessible Web UI & Fast CLI**:
  - Web UI with dynamic corpus-aware sample prompts, live background staleness detection without reload, offline/backend-down status indicator with human-readable error messages, clickable keyboard-focusable citations, focus-trapped Note Viewer and Benchmarks modals, mobile-friendly touch targets (≥ 44 px) and Jump-to-Sources navigation, recent query history, and shareable `?q=` links.
  - Unified `rag` CLI (`index`, `search`, `ask`, `chat`, `stats`, `eval`, `serve`) with friendly port-in-use guidance, interactive `rag chat` commands (`:help`, `:sync`, `:stats`, `:quit`), and warm in-memory querying.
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

> **First run & warm-query note**: On the very first run, `fastembed` downloads the multilingual ONNX model (~240 MB) once into the local cache. Each one-shot `rag ask` CLI invocation loads the model (~2 s cold start); for fast warm queries (~15–80 ms retrieval), use `rag chat` or `rag serve`.

---

## CLI Usage

All CLI commands default to `sample_corpus/` (if present) and respect `RAG_EMBEDDING_PROVIDER`, `RAG_EMBEDDING_MODEL`, and `RAG_INDEX_DIR` environment variables.

```bash
# Incrementally index your own notes folder
rag index --kb-dir /path/to/your/notes --index-dir .rag_index

# Ask a single question (one-shot; loads model per call)
rag ask "How does Raft elect a leader?"
rag ask "KV Cache 是如何加速 Transformer 推理的？"
rag ask "How does FlashAttention avoid writing the attention matrix to HBM?"

# Start an interactive chat session (keeps model warm in memory; supports :help, :sync, :stats, :quit)
rag chat --kb-dir sample_corpus

# Debug raw retrieval with metadata filters
rag search "OAuth 2.0 PKCE" --mode hybrid --file-type pdf --top-k 5

# Inspect index metadata and indexed documents
rag stats --index-dir .rag_index

# Start the Web UI on your own notes folder (use --port if 8000 is busy)
rag serve --kb-dir /path/to/your/notes --port 8000
```

| Command | Purpose |
| :--- | :--- |
| `rag index` | Incrementally ingest `.md`, `.markdown`, `.pdf`, and `.txt` files (skips corrupt files cleanly; detects non-UTF-8 encodings) |
| `rag ask "<question>"` | One-shot retrieve + grounded answer (loads model per call; use `rag chat` or `rag serve` for warm queries) |
| `rag chat` | Interactive REPL keeping embeddings & index warm in memory (`:help`, `:sync`, `:stats`, `:quit`) |
| `rag search "<query>"` | Inspect ranked chunks, channels (`bm25+dense`), paths, and line/page numbers |
| `rag stats` | Show index metadata, embedding model, and indexed files |
| `rag eval` | Run the retrieval & groundedness benchmark on `sample_corpus` (or a custom `--kb-dir` / `--dataset`) |
| `rag serve` | Launch the FastAPI backend and accessible Web UI (friendly error if port is in use) |

---

## Evaluation Benchmarks

### 1. Built-in `sample_corpus` Reference Benchmark (8 Documents, 38 Questions)

Measured specifically on the bundled 8-document bilingual `sample_corpus/` (7 Markdown files + 1 PDF, 36 chunks) across English, Chinese, cross-lingual (EN ↔ 中文), metadata-filtered PDF, and unanswerable queries via `rag eval --kb-dir sample_corpus --dataset eval/benchmark_dataset.json`:

| Configuration | R@1 | R@3 | R@5 | MRR | nDCG@5 | Cite Prec | Abst Acc | Cross-Lingual | p50 ms |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `bm25` | 0.859 | 0.947 | 0.947 | 0.917 | 0.911 | 1.000 | 1.000 | 0.500 | 4.6 |
| `hash-hybrid` (baseline) | 0.794 | 0.859 | 0.859 | 0.833 | 0.836 | 1.000 | 1.000 | 0.333 | 5.3 |
| `dense-multilingual` | 0.859 | 0.918 | 0.976 | 0.922 | 0.922 | 1.000 | 1.000 | **1.000** | 455.1 |
| `hybrid-multilingual` *(default)* | **0.918** | **0.947** | **0.976** | **0.962** | **0.952** | **1.000** | **1.000** | **1.000** | 551.8 |
| `hybrid-multilingual+rerank` | 0.888 | 0.918 | 0.976 | 0.936 | 0.932 | 1.000 | 1.000 | **1.000** | 1054.9 |

*Note: These numbers are measured on the 8-document `sample_corpus` and serve as a fast regression benchmark. p50 latency includes end-to-end retrieval plus neural sentence grounding on CPU.*

### 2. Larger Mixed-Corpus Held-Out Evaluation (66 Files, 127 Chunks, 44 Held-Out Queries)

To evaluate realistic personal-notes scale beyond `sample_corpus`, we tested `hybrid-multilingual` + `LocalExtractiveLLM` on a held-out 66-file mixed corpus (35 EN Markdown notes, 20 中文 Markdown notes, 5 near-duplicate lecture summaries, 2 long `.txt` notes, 1 Latin-1 `.txt` note, and 3 hard-wrapped PDFs) with 42 held-out questions (12 EN, 8 中文, 8 EN↔中文 cross-lingual, 14 out-of-corpus including near-domain CS/ML topics) plus 2 deleted-note abstention checks:

| Corpus | Abstention Precision | Abstention Recall | Abstention F1 | In-Corpus Accuracy | Cross-Lingual Accuracy | Same-Language Rate | Fragments / Heading Leaks | Deleted-Note Abstention |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `sample_corpus` (8 docs, 18 held-out) | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **0 / 0** | n/a |
| `mixed_corpus` (66 files, 42 held-out + 2 deleted) | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **0 / 0** | **2 / 2** |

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
├── ingest/        # Multi-format loaders (.md frontmatter, .pdf reflow via pypdf, .txt encoding detection) + SHA-256
├── chunking/      # Fence-aware Markdown ATX heading splitter with breadcrumb paths
├── index/         # In-memory ChunkIndex + persistent SQLite & NumPy incremental store + staleness detection
├── embeddings/    # Multilingual ONNX FastEmbedProvider, OpenAIEmbeddingProvider, HashEmbeddingProvider
├── retrieve/      # BM25 (EN + CJK bigrams), Dense cosine, RRF fusion, deduplication, Cross-Encoder rerank
├── augment/       # Citation-ready prompt builder, Markdown/HTML sanitizer, citation verifier, abstention detector
├── llm_client/    # Cross-lingual LocalExtractiveLLM, OllamaChatLLM, OpenAILLMProvider, test fakes
├── evaluation/    # Recall@k, MRR, nDCG@k, Citation Precision, Cross-Lingual, Abstention, Latency harness
├── api/           # FastAPI REST API (/api/query, /api/ingest, /api/stats, /api/source, /api/eval, /api/health)
├── ui/            # Accessible, responsive single-file Web UI with focus-trapped modals, live staleness, and mobile UX
└── cli/           # Unified `rag` CLI + legacy `rag-ask` entrypoint
sample_corpus/     # Bundled 8-document bilingual technical corpus (7 Markdown + 1 PDF)
eval/              # 38-question reference benchmark dataset (incl. EN↔ZH cross-lingual) + JSON results
tests/             # 116 unit & integration tests (pytest + FastAPI TestClient)
```

---

## Development & Quality Checks

```bash
pytest -q                # 116 unit & integration tests
ruff check src tests     # Lint & import hygiene
mypy src                 # Static type checking
```

Earlier design notes are in [ARCHITECTURE_AUDIT.md](ARCHITECTURE_AUDIT.md).

## Author

Designed and built by Chichi Zhang.
