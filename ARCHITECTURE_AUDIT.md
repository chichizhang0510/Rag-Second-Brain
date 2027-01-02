# Architecture & Modernization Audit — Rag-Second-Brain

> Historical audit of the original Markdown-only, BM25 pipeline. The current implementation is described in [README.md](README.md).

**Scope:** ingestion/chunking, embedding/indexing, retrieval, generation, CLI, dependencies, repository hygiene, evaluation readiness.  
**Baseline:** `main` @ M1 (Markdown chunking → BM25-only retrieve → prompt augment → OpenAI-compatible chat).  
**Target:** 2026 production-grade modular RAG with hybrid retrieval, citations, and a measurable evaluation harness.

---

## 1. Current architecture (as found)

```
knowledge_base/*.md
        │
        ▼
  chunking/pipeline  ──►  list[Chunk]   (rebuilt on every query)
        │
        ▼
  retrieve/BM25Retriever  ──►  list[RetrievalHit]   (lexical only)
        │
        ▼
  augment/build_messages  ──►  chat messages
        │
        ▼
  llm_client/generate_answer  ──►  plain text (no citation contract)
```

| Layer | Implementation | Status |
| --- | --- | --- |
| Ingestion | Recursive `*.md` loader + ATX heading splitter | Working, Markdown-only |
| Chunking | Stateful fence-aware `MarkdownSplitter` | Solid M1; filename/API inconsistency |
| Embedding / vector index | **Absent** | Critical gap |
| Sparse retrieval | In-memory BM25Okapi + bilingual char/word tokenize | Working |
| Fusion / rerank | **Absent** | Critical gap |
| Augment | System templates + context budget truncation | Working |
| Generation | OpenAI SDK Chat Completions | Working; single-provider |
| Evaluation | **Absent** | Critical gap |
| Persistence | None (index rebuilt per request) | Bottleneck |
| Config | Scattered env reads + CLI flags | Fragile |

---

## 2. Issues found

### 2.1 Architectural bottlenecks

1. **BM25-only retrieval.** Semantic paraphrases fail (e.g. “topo sort” vs “拓扑排序”). No dense path, no fusion.
2. **Full re-ingest every query.** `retrieve_from_directory` re-walks the KB and rebuilds BM25 on each ask. Fine for demos; unusable as a service.
3. **No pluggable retrieval interface.** Pipeline hard-wires `BM25Retriever`. Comments mention future `EmbeddingRetriever`, but no protocol/ABC exists.
4. **No reranking stage.** Top-k BM25 noise goes straight into the prompt.
5. **No grounded citation contract.** Context headers show `source` / `heading_path`, but answers are free text with no structured citation IDs or post-check.
6. **Monolithic LLM binding.** `llm_client` owns dotenv, OpenAI client construction, and chat call. No provider protocol for mocks or alternate backends.
7. **Package layout debt.** Project name `rag-practice1`, PascalCase module `MarkdownSplitter.py`, `docs/` referenced in README but **gitignored and missing**, scripts duplicate CLI path-hacking.
8. **H1 mega-chunks with last-heading labels.** Nested H2/H3 never became retrieval units; `heading` / `heading_path` tracked the *last* nested title while the body was the whole H1 slab — so labels routinely disagreed with content (e.g. Prim label wrapping Kahn/topological-sort text). H4+ headings (500+) stayed as body noise.
9. **Zero-score top-k fill.** Default `min_score=0.0` kept BM25 zeros, so nonsense queries still returned five hits.
10. **`--dry-run` did not print the assembled prompt** despite README claiming prompt inspection; only a stderr count line was emitted.
11. **Line-coverage theater.** Unit tests hit ~100% of `src/` branches while locking almost no retrieval *quality* (no golden queries, no chunk-identity assertions). `.coveragerc` measured only `src/chunking`.

### 2.2 Outdated RAG practices (vs 2026 baseline)

| Practice | M1 state | Expected |
| --- | --- | --- |
| Hybrid dense + sparse | Sparse only | Dense + BM25 + RRF (or learned fusion) |
| Index lifecycle | Ephemeral | Build once, query many; optional on-disk |
| Chunk metadata | Basic paths | Stable IDs, line spans, citation-ready |
| Rerank | None | Optional cross-encoder / lightweight scorer |
| Groundedness | Prompt-only | Citation IDs + eval fixtures |
| Evaluation | Manual eyeballing | Recall@k, MRR, groundedness harness |
| Config | Ad-hoc `os.environ` | Structured settings object |
| Typing / errors | Partial | Strict types, domain exceptions end-to-end |

### 2.3 Security & configuration

1. **API key handling is OK** (env + `.env` gitignored; no keys in source). Keep that invariant.
2. **Error messages reference missing docs** (`docs/Environment_Setup_Guide.md`), which confuses operators.
3. **No validation** of `top_k`, temperature ranges, or KB path beyond `is_dir`.
4. **`.gitignore` excludes `docs/`**, so design docs never ship with the repo — portfolio and onboarding suffer.
5. **Secrets surface area:** `load_dotenv()` from CWD only — fragile if CLI is invoked from another directory (mitigate via settings that resolve repo root).

### 2.4 Missing evaluation

- No golden queries, no relevance labels, no Recall@k / MRR.
- No groundedness checks (answer cites only retrieved chunk IDs).
- Coverage exists for units, but nothing measures *retrieval quality* or *faithfulness*.

### 2.5 Repository bloat & hygiene

| Path | Approx. size | Issue |
| --- | --- | --- |
| `knowledge_base/picture/` | ~13 MB | Images unused by Markdown RAG path |
| `coding fundamentals.assets/` | ~828 KB | Drawio/PNG assets not ingested |
| `Computer Science 101 .../*.pdf` | ~1.9 MB | PDF not supported by loader |
| `.DS_Store` files | small | Should not be tracked |
| Broken README → `docs/*` links | — | Docs directory absent / ignored |

Markdown notes (~0.6 MB) are the actual corpus. Binary assets inflate clones without helping retrieval.

### 2.6 Code-quality smells

- Extremely verbose / copy-pasted Chinese comments and incorrect docstrings (e.g. `_start_new_section` docs describe a boolean return).
- Inconsistent language mix in public docs vs code.
- Scripts insert `sys.path` instead of relying on the installed package.
- `export.py` / preview scripts are useful for debugging but not wired into a clean `rag index` / `rag eval` UX.
- Character-level CJK tokenization is a known M1 compromise; acceptable as sparse default if dense path covers semantics.

### 2.7 What is already good

- Clear stage separation: chunk → retrieve → augment → generate.
- Frozen dataclasses for `Chunk`, `RetrievalHit`, `AskContext`.
- Fence-aware Markdown splitting with heading stack / path breadcrumbs.
- Context budget controls in augment.
- LLM exception mapping with distinct CLI exit codes.
- Existing pytest suite (offline-friendly for chunking/retrieve/CLI dry-run).

---

## 3. Upgrade design (executed in this branch)

### 3.1 Target pipeline

```
                    ┌── SparseRetriever (BM25) ──┐
Chunks ──► Index ───┤                            ├──► RRF fusion ──► optional rerank ──► Hits
                    └── DenseRetriever (vectors) ┘
                                                              │
                                                              ▼
                                              Augment + citation IDs ──► LLM provider
                                                              │
                                                              ▼
                                              Answer + Citation[] (+ eval harness)
```

### 3.2 Module map

| Module | Responsibility |
| --- | --- |
| `src/config/` | Structured `RagSettings` (env + defaults), no scattered `os.environ` |
| `src/embeddings/` | `EmbeddingProvider` protocol; deterministic `HashEmbeddingProvider` (offline); optional OpenAI |
| `src/index/` | In-memory chunk corpus + dense vector matrix; build-once API |
| `src/retrieve/` | Sparse BM25, dense cosine, **RRF fusion**, optional reranker, hybrid pipeline |
| `src/augment/` | Context formatting with stable citation markers `[n]` / `chunk_id` |
| `src/llm_client/` | `LLMProvider` protocol + OpenAI impl + `FakeLLMProvider` for tests |
| `src/evaluation/` | Recall@k, MRR, groundedness over JSON fixtures |
| `src/cli/` | Hybrid flags, index reuse, dry-run, eval entry |
| `src/chunking/` | Rename splitter module; keep heading logic; thin `Chunker` protocol |

### 3.3 Hybrid retrieval details

- **Candidate pools:** each channel retrieves `fusion_k` (default `max(top_k * 4, 20)`).
- **RRF:** `score(d) = Σ 1 / (rrf_k + rank_i(d))` across channels present.
- **Dense offline:** feature-hash bag-of-tokens → L2-normalized vectors (deterministic, no API key).
- **Dense online (optional):** OpenAI embeddings when configured.
- **Rerank (optional):** lexical overlap + fused score blend; protocol allows swapping a cross-encoder later.

### 3.4 Citations & groundedness

- Each hit rendered as `[n] id=<chunk_id> source=... path=...`.
- System prompt requires citing `[n]` for claims drawn from context.
- Eval groundedness: every `[n]` in the answer must map to a provided hit; answers with invented sources fail.

### 3.5 Evaluation harness

- Fixtures under `tests/evaluation/fixtures/` with `{query, relevant_chunk_ids}`.
- Metrics: `recall_at_k`, `mrr`, `groundedness_score`.
- All tests use `HashEmbeddingProvider` + `FakeLLMProvider` — **no external API keys required**.

### 3.6 Chunking correctness (P0 follow-up)

- Every H1–H3 opens its own section (no more H1 mega-chunks swallowing nested headings).
- Section title is prefixed into chunk `text` so generation and sparse/dense index see the label.
- Preamble lines before the first heading are retained as a `<preamble>` chunk.
- BM25 drops exact zero-score padding; `--dry-run` prints system/user messages to stdout.

### 3.7 Hygiene actions

- Stop tracking KB binaries (pictures, PDFs, asset folders, `.DS_Store`); keep Markdown notes.
- Stop ignoring `docs/` (or make README self-contained — this branch favors a self-contained README + this audit).
- Align package metadata with repository name (`rag-second-brain`).
- Slim scripts to thin wrappers over library entry points.
- Strict typing, lean comments, structured errors.
- Declare `httpx` in dev deps (tests import it); measure coverage over all of `src/`.

### 3.7 Non-goals (explicit)

- Persistent vector DB (Chroma/Qdrant/pgvector) — interface-ready via `ChunkIndex`, but in-memory is enough for this portfolio corpus.
- Multi-format parsers (PDF/HTML) — Markdown remains the supported ingest format.
- Hosted API/UI server — CLI + library API only in this pass.

---

## 4. Risk notes

- Changing default retrieval from BM25-only to hybrid may reorder hits; CLI keeps `--retriever {bm25,dense,hybrid}` for A/B.
- Hash embeddings are for offline determinism, not SOTA quality; document that production should set a real embedding provider.
- Removing binary KB assets does not change Markdown retrieval behavior.

---

## 5. Success criteria

- [x] Audit document (this file) lists issues and design.
- [x] Hybrid retrieval (dense + BM25 + RRF) with optional rerank.
- [x] Citation-aware augment + provider separation.
- [x] Evaluation harness with Recall/MRR/groundedness.
- [x] Pytest green offline (no API keys).
- [x] README portfolio-ready; binary KB bloat untracked; PR opened.
