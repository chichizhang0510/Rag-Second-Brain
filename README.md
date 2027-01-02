# Rag-Second-Brain

Local-first bilingual (English & 中文) hybrid RAG over Markdown, PDF, and plain-text notes — zero API keys required.

Index your personal notes once with incremental SHA-256 diffing, retrieve candidates with BM25 + multilingual ONNX neural embeddings + Reciprocal Rank Fusion (RRF), and ground answers with a local multilingual cross-encoder (`BAAI/bge-reranker-v2-m3-int8`) over contiguous sentence windows with `[1..n]` citations and calibrated abstention.

---

## Key Capabilities

- **Multilingual Cross-Encoder Grounding (EN ↔ 中文)**: Combines `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` embeddings with `BAAI/bge-reranker-v2-m3-int8` (INT8 ONNX, lazy-loaded and shared in memory) to score retrieved passages and heading-aware contiguous sentence windows. Prefers same-language answers when evidence exists, and answers cross-lingually with explicit labels (`(From Chinese notes)` / `（摘自英文笔记）`) when drawing from the other language.
- **Single-Threshold Calibrated Abstention & Consistent Evidence Labels**: Uses one dev-calibrated cross-encoder threshold (`0.25`) for abstention and maps the same calibrated score to both the answer evidence badge (`High` / `Medium`) and per-source relevance labels. Citations are renumbered `[1..n]` in order of appearance, leading discourse connectors (`However,`, `此外，`) are stripped, and colon-only stubs are avoided.
- **Resilient Ingestion & PDF Header Stripping**: SQLite + NumPy (`index.db` + `vectors.npy`) with SHA-256 content hashing. Rejoins hard-wrapped PDF lines (Latin with de-hyphenation and CJK), strips repeated per-page running headers and standalone title-case page headings from prose bodies, silences noisy `pypdf` warnings on corrupt PDFs, detects non-UTF-8 encodings (e.g. CP1252/Latin-1) with warnings, and clearly explains empty or unsupported-only folders.
- **Multi-Turn Follow-Ups & Accessible Web UI**:
  - Short and pronoun follow-ups (`Why?`, `Tell me more`, `What about the other one?`, `它和快照隔离有什么关系？`) carry the previous question's topic automatically in both `rag chat` (reset with `:clear`) and the Web UI (reset with `New Topic`).
  - Web UI includes pipeline-verified corpus-aware suggestion chips (filtering `<preamble>`, dates, and bare titles), live background staleness detection without reload, an `Online` / `Server Offline` indicator with human-readable error copy, focus-trapped Note Viewer and Benchmarks modals, responsive mobile Benchmarks cards, ≥ 44 px mobile touch targets, and Jump-to-Sources navigation.
- **Optional Local LLM Mode (Off by Default)**: Works 100% offline with the built-in local cross-encoder answerer (`--llm local`), or connects to a local Ollama model such as `qwen2.5:3b` (`--llm ollama`) or an OpenAI-compatible endpoint (`--llm openai`) without ever requiring an API key for local use.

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

> **Models, memory & latency note**: On the first run, `fastembed` caches the multilingual bi-encoder (~240 MB) and the INT8 multilingual cross-encoder `BAAI/bge-reranker-v2-m3-int8` (~570 MB). Both models load lazily on first use and are shared within the process (~1.5–1.9 GB RSS on CPU once both models are active). One-shot `rag ask` loads models per invocation (~2–4 s cold start); use `rag chat` or `rag serve` for warm queries (p50 ~1.5 s on `sample_corpus`, ~3.1 s on the 698-chunk `knowledge_base` on CPU).

---

## CLI Usage

All CLI commands default to `sample_corpus/` (if present) and respect `RAG_EMBEDDING_PROVIDER`, `RAG_EMBEDDING_MODEL`, `RAG_RERANK_MODEL`, and `RAG_INDEX_DIR`.

```bash
# Incrementally index your own notes folder
rag index --kb-dir /path/to/your/notes --index-dir .rag_index

# Ask a single question (English, Chinese, or cross-lingual)
rag ask "How does epoll differ from select?"
rag ask "CAP 定理说了什么？"

# Start an interactive chat session with follow-up context (:help, :clear, :sync, :stats, :quit)
rag chat --kb-dir sample_corpus

# Inspect raw retrieval hits with metadata filters
rag search "OAuth 2.0 PKCE" --mode hybrid --file-type pdf --top-k 5

# Start the Web UI on your own notes folder (validates --port 1..65535 and detects port conflicts)
rag serve --kb-dir /path/to/your/notes --port 8000
```

| Command | Purpose |
| :--- | :--- |
| `rag index` | Incrementally ingest `.md`, `.markdown`, `.pdf`, and `.txt` files (skips corrupt files cleanly; detects non-UTF-8 encodings) |
| `rag ask "<question>"` | One-shot retrieve + grounded answer (loads models per call; use `rag chat` or `rag serve` for warm queries) |
| `rag chat` | Interactive REPL keeping models warm in memory with follow-up context (`:help`, `:clear`, `:sync`, `:stats`, `:quit`) |
| `rag search "<query>"` | Inspect ranked chunks, channels (`bm25+dense`), paths, and line/page numbers |
| `rag stats` | Show index metadata, embedding model, and indexed files |
| `rag eval` | Run the 38-question retrieval benchmark on `sample_corpus` (or a custom `--kb-dir` / `--dataset`) |
| `rag serve` | Launch the FastAPI backend and accessible Web UI |

---

## Reproducible Evaluation

### 1. Natural-Question End-to-End Evaluation (`sample_corpus` + `knowledge_base`)

Published in [`eval/natural_eval_dataset.json`](eval/natural_eval_dataset.json) and reproducible via:

```bash
python scripts/run_natural_eval.py
```

Every case retrieves and answers using natural user questions (never keyword `query` strings) across both bundled corpora (`sample_corpus`: 8 files / 36 chunks; `knowledge_base`: 3 course-note files / 698 chunks), spanning English, Chinese, EN↔中文 cross-lingual, PDF, follow-up, out-of-corpus, and near-miss queries. The single abstention threshold (`0.25`) was calibrated on the `dev` split (36 cases); the numbers below are from the untouched held-out **`test` split (38 cases)**:

| Held-Out Split | Cases | Overall Pass | Abstention Precision | Abstention Recall | Abstention F1 | In-Corpus Acc | Cross-Lingual Acc | Follow-Up Acc | PDF Header Leaks / Fragments | p50 / p95 ms |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **All held-out `test`** | 38 | **0.921** | 0.833 | **1.000** | 0.909 | 0.944 | **1.000** | **1.000** | **0 / 0** | 1819 / 6960 |
| `sample_corpus` (`test`) | 22 | **0.955** | 0.833 | **1.000** | 0.909 | **1.000** | **1.000** | **1.000** | **0 / 0** | 1456 / 2127 |
| `knowledge_base` (`test`) | 16 | **0.875** | 0.833 | **1.000** | 0.909 | 0.875 | **1.000** | n/a | **0 / 0** | 3095 / 7155 |

*Scope & limitations: These metrics measure the default zero-key `LocalExtractiveLLM` + `BAAI/bge-reranker-v2-m3-int8` pipeline on CPU against the two bundled corpora. On dense 698-chunk notes with mixed EN/ZH tables and LaTeX (`knowledge_base`), extractive answers occasionally abstain on broad comparison questions (2 false abstentions on `test`) or quote a terse bullet when no full prose summary exists.*

### 2. Retrieval-Only Reference Benchmark (`sample_corpus`, 38 Questions)

Measured specifically on the bundled 8-document `sample_corpus/` via `rag eval --kb-dir sample_corpus --dataset eval/benchmark_dataset.json` (saved in `eval/benchmark_results.json`):

| Configuration | R@1 | R@3 | R@5 | MRR | nDCG@5 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `bm25` | 0.859 | 0.947 | 0.947 | 0.917 | 0.911 |
| `hash-hybrid` (baseline) | 0.794 | 0.859 | 0.859 | 0.833 | 0.836 |
| `dense-multilingual` | 0.859 | 0.918 | 0.976 | 0.922 | 0.922 |
| `hybrid-multilingual` *(default)* | **0.918** | **0.947** | **0.976** | **0.962** | **0.952** |

---

## Optional Local LLM Mode (Off by Default)

The default mode (`--llm local`) requires no LLM server and no API key. If you want generative synthesis grounded strictly in retrieved `[i]` citations using a local multilingual model via [Ollama](https://ollama.com):

```bash
ollama pull qwen2.5:3b
export OLLAMA_MODEL=qwen2.5:3b
rag ask "Summarize Raft leader election" --llm ollama
# or select 'Ollama (Local LLM)' in the Web UI under Search & Model Options
```

OpenAI-compatible endpoints are also supported via `OPENAI_API_KEY` + `--llm openai`.

---

## Development & Quality Checks

```bash
pytest -q                            # 124 unit & integration tests
ruff check src tests                 # Lint & import hygiene
mypy src                             # Static type checking
python scripts/run_natural_eval.py   # Reproducible dev/test natural-question evaluation
```

Earlier design notes are in [ARCHITECTURE_AUDIT.md](ARCHITECTURE_AUDIT.md).

## Author

Designed and built by Chichi Zhang.
