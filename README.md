# Rag-Second-Brain

Local-first bilingual (English & 中文) hybrid RAG over Markdown, PDF, and plain-text notes — zero API keys required.

Index your personal notes once with incremental SHA-256 diffing, retrieve candidates with BM25 + multilingual ONNX neural embeddings + Reciprocal Rank Fusion (RRF), and ground answers with local cross-encoder scoring or an optional local Ollama LLM with inline `[1..n]` citations and calibrated abstention.

---

## Key Capabilities

- **Multilingual Hybrid Retrieval (EN ↔ 中文)**: Combines BM25 keyword search with multilingual ONNX embeddings and Reciprocal Rank Fusion (RRF), plus local cross-encoder reranking (`BAAI/bge-reranker-v2-m3-int8`, lazy-loaded and shared in memory).
- **Grounded Answers & Calibrated Abstention**: Supports 100% offline extractive grounding by default (`--llm local`) as well as optional local LLM synthesis via Ollama (`--llm ollama`) or an OpenAI-compatible API (`--llm openai`). Every factual claim is tied to numbered `[1..n]` citations; when evidence is insufficient, the assistant explicitly abstains rather than guessing.
- **Resilient Ingestion & PDF Extraction**: Incremental SQLite + NumPy index (`index.db` + `vectors.npy`) with SHA-256 content diffing, structure-aware Markdown/PDF parsing, automatic non-UTF-8 encoding detection, and clean reporting of corrupt or unsupported files.
- **Accessible Web UI with SSE Streaming**:
  - Progressive SSE streaming via `POST /api/query/stream` (with automatic JSON fallback to `POST /api/query`), active mode badge (`Extractive` / `Local LLM (Ollama)`), and per-sub-query coverage display.
  - Pipeline-verified natural-language suggestion chips generated in the corpus language and cached per index version (hidden automatically if no grounded chip can be verified).
  - Client- and server-side query length limit (1,000 characters), adaptive offline health backoff without console spam, focus-trapped Note Viewer and Benchmarks modals, ≥ 44 px mobile touch targets, and 0 axe-core WCAG A/AA violations.

---

## Quickstart (Zero API Keys)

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

Open **http://127.0.0.1:8000** in your browser.

> **Models, memory & latency note**: On the first run, `fastembed` caches the multilingual bi-encoder (~240 MB) and the INT8 multilingual cross-encoder (~570 MB). Both load lazily on first use and are shared within the process (~1.5–1.9 GB RSS on CPU once both models are active). One-shot `rag ask` pays model load time on each invocation (~2–4 s cold start); use `rag chat` or `rag serve` to keep models warm in memory (warm CPU p50 ~1–2 s on small corpora, ~3–7 s on dense 600+ chunk corpora).

---

## CLI Usage

All CLI commands default to `sample_corpus/` (if present) and respect `RAG_EMBEDDING_PROVIDER`, `RAG_EMBEDDING_MODEL`, `RAG_RERANK_MODEL`, `OLLAMA_MODEL`, and `RAG_INDEX_DIR`.

```bash
# Incrementally index your own notes folder
rag index --kb-dir /path/to/your/notes --index-dir .rag_index

# Ask a single question (English, Chinese, or cross-lingual)
rag ask "How does epoll differ from select?"
rag ask "CAP 定理说了什么？"

# Start an interactive chat session with follow-up context (:help, :clear, :sync, :stats, :quit)
rag chat --kb-dir sample_corpus

# Inspect raw retrieval hits with metadata filters
rag search "epoll" --top-k 2
rag search "OAuth 2.0 PKCE" --mode hybrid --file-type pdf --top-k 3

# Inspect index metadata and indexed documents
rag stats

# Start the Web UI on your own notes folder (validates --port 1..65535 and detects port conflicts)
rag serve --kb-dir /path/to/your/notes --port 8000
```

| Command | Purpose |
| :--- | :--- |
| `rag index` | Incrementally ingest `.md`, `.markdown`, `.pdf`, and `.txt` files (skips corrupt files cleanly; detects non-UTF-8 encodings) |
| `rag ask "<question>"` | One-shot retrieve + grounded answer (loads models per call; use `rag chat` or `rag serve` for warm queries) |
| `rag chat` | Interactive REPL keeping embedding and reranker models loaded in memory (`:help`, `:clear`, `:sync`, `:stats`, `:quit`) |
| `rag search "<query>"` | Inspect ranked chunks, channels (`bm25+dense`), paths, and line/page numbers |
| `rag stats` | Show index metadata, embedding model, and indexed files |
| `rag eval` | Run the 38-question retrieval benchmark on `sample_corpus` (or a custom `--kb-dir` / `--dataset`) |
| `rag serve` | Launch the FastAPI backend (REST + SSE streaming) and accessible Web UI |

---

## Reproducible Evaluation

### 1. Strict Deterministic End-to-End Evaluation (128 Cases, 3 Corpora)

Published in [`eval/strict_eval_dataset.json`](eval/strict_eval_dataset.json) (using `StrictEvalCase` from `src/contracts.py`) and reproducible via:

```bash
# Run full 128-case strict eval in local extractive mode
python scripts/run_strict_eval.py --mode extractive --json-out eval/strict_eval_results.json

# Run with local Ollama LLM mode or filter by split / corpus
python scripts/run_strict_eval.py --mode ollama --split test
python scripts/run_strict_eval.py --mode extractive --corpus custom_pdf
```

**Strict grading rules (no lenient single-keyword pass):**
- **Required facts (`required_facts`)**: EVERY atomic fact listed for an answerable case must be covered (not just any one keyword).
- **Expected sources (`expected_sources`)**: At least one actually cited chunk (`cited_indices`) must come from the true source file/section.
- **Forbidden claims (`forbidden_claims`)**: Any hallucinated or wrong-number claim (e.g. confusing 7-day vs 14-day retention) fails the case immediately.
- **Multi-turn follow-ups**: Executed turn by turn with conversation history; repeating the previous turn's answer fails the case.
- **Isolated splits**: 42 `dev` cases and 86 untouched `test` cases across `sample_corpus` (54), `knowledge_base` (50), and a committed multi-page `custom_pdf` fixture (`eval/fixtures/custom_engineering_handbook.pdf`, 24).

**Current extractive-mode baseline** (saved in [`eval/strict_eval_results.json`](eval/strict_eval_results.json)):

| Slice | Cases | Overall Pass | In-Corpus | Cross-Lingual | Follow-Up | Multi-Part | Abstention | False Abstain | False Answer | Source Citation Acc | Fact Coverage |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **All (dev + test)** | 128 | **0.578** | 0.594 | 0.526 | 0.385 | 0.182 | **1.000** | 0.143 | **0.000** | 0.786 | 0.698 |
| `dev` split | 42 | **0.643** | 0.652 | 0.667 | 0.500 | 0.250 | **1.000** | 0.027 | **0.000** | 0.838 | 0.740 |
| `test` split (held-out) | 86 | **0.547** | 0.565 | 0.462 | 0.333 | 0.143 | **1.000** | 0.200 | **0.000** | 0.760 | 0.674 |
| `sample_corpus` | 54 | **0.815** | 0.926 | 0.889 | 0.500 | 0.200 | **1.000** | 0.021 | **0.000** | 0.979 | 0.903 |
| `custom_pdf` | 24 | **0.667** | 0.833 | 0.333 | 0.333 | 0.333 | **1.000** | 0.191 | **0.000** | 0.810 | 0.763 |
| `knowledge_base` | 50 | **0.280** | 0.200 | 0.143 | 0.250 | 0.000 | **1.000** | 0.250 | **0.000** | 0.568 | 0.394 |

*Why the strict baseline is much lower than earlier keyword checks*: On dense, formula-heavy mixed EN/ZH course notes (`knowledge_base`) and compound multi-part questions, pure extractive sentence selection struggles to synthesize multiple sections at once. Achieving high accuracy across all three corpora is the exact purpose of the ongoing retrieval, chunking, query-planning, and local Ollama synthesis architecture.

### 2. Retrieval-Only Reference Benchmark (`sample_corpus`, 38 Questions)

Generated directly from [`eval/benchmark_results.json`](eval/benchmark_results.json) via `src/evaluation/benchmark_format.py` (the same canonical formatter used by the Web UI Benchmarks dialog):

| Config | R@1 | R@3 | R@5 | MRR | nDCG@5 | Abstention | Cross-Lingual | p50 Latency |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `bm25` | 0.859 | 0.947 | 0.947 | 0.917 | 0.911 | 1.000 | 0.500 | 4.6 ms |
| `hash-hybrid (baseline)` | 0.794 | 0.859 | 0.859 | 0.833 | 0.836 | 1.000 | 0.333 | 5.3 ms |
| `dense-multilingual` | 0.859 | 0.918 | 0.977 | 0.922 | 0.922 | 1.000 | 1.000 | 455.1 ms |
| `hybrid-multilingual` | 0.918 | 0.947 | 0.977 | 0.962 | 0.952 | 1.000 | 1.000 | 551.8 ms |
| `hybrid-multilingual+rerank` | 0.888 | 0.918 | 0.977 | 0.936 | 0.932 | 1.000 | 1.000 | 1054.9 ms |

---

## Optional Local LLM Mode (Ollama)

The default mode (`--llm local`) requires no LLM server and no API key. For generative synthesis grounded strictly in retrieved `[1..n]` citations using a local multilingual model via [Ollama](https://ollama.com):

```bash
# Install Ollama from https://ollama.com and pull a local multilingual model
ollama pull qwen2.5:7b
export OLLAMA_MODEL=qwen2.5:7b

rag ask "Compare B+ Trees and LSM-Trees for write-heavy workloads" --llm ollama
# or select "Ollama (Local LLM)" in the Web UI under Search & Model Options
```

OpenAI-compatible endpoints are also supported via `OPENAI_API_KEY` + `--llm openai`.

---

## What It Can't Do (Current Limitations)

- **No OCR for scanned image-only PDFs**: Text-selectable PDFs are parsed directly, but scanned PDFs without an embedded text layer are not OCR'd.
- **Extractive mode cannot synthesize across distant sections**: Without a generative LLM (Ollama/OpenAI), multi-part questions spanning multiple files or requiring prose synthesis from tables/formulas have low coverage (see the 18.2% multi-part baseline above).
- **CPU latency and memory**: Running the neural bi-encoder + multilingual cross-encoder on CPU uses ~1.5–1.9 GB RSS and takes ~1–7 s per query depending on corpus size.
- **Single-user local server**: Designed for localhost personal use; there is no built-in multi-tenant authentication or cloud sync.
- **Query length cap**: Queries are capped at 1,000 characters in the API and Web UI to prevent pathological reranking latency.

---

## Development & Quality Checks

```bash
pytest -q                                                # Unit & integration tests
ruff check src tests scripts                             # Lint & import hygiene
mypy src                                                 # Static type checking
python scripts/run_strict_eval.py --mode extractive      # 128-case strict deterministic eval
```

Earlier design notes are in [ARCHITECTURE_AUDIT.md](ARCHITECTURE_AUDIT.md).

## Author

Designed and built by Chichi Zhang.
