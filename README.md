# Rag-Second-Brain

Personal knowledge-base RAG: Markdown ingest → **hybrid retrieval** (BM25 + dense vectors + RRF) → citation-aware prompting → OpenAI-compatible generation, with an offline **evaluation harness**.

See [`ARCHITECTURE_AUDIT.md`](ARCHITECTURE_AUDIT.md) for the M1 bottleneck analysis and the modernization design behind this layout.

## Architecture

```
knowledge_base/*.md
        │
        ▼
  chunking (heading-aware Markdown)
        │
        ▼
  ChunkIndex  ──►  BM25  ──┐
                 dense   ──┼──► RRF ──► optional rerank ──► hits
                           │
                           ▼
              augment + citation markers [n]
                           │
                           ▼
              LLMProvider (OpenAI or Fake for tests)
```

| Package | Role |
| --- | --- |
| `src/chunking/` | Pluggable Markdown split → `Chunk` |
| `src/embeddings/` | `EmbeddingProvider` (`Hash` offline, OpenAI optional) |
| `src/index/` | Build-once in-memory corpus + vectors |
| `src/retrieve/` | BM25, dense cosine, **RRF fusion**, optional rerank |
| `src/augment/` | Context budget + grounded citation table |
| `src/llm_client/` | `LLMProvider` protocol + OpenAI / Fake |
| `src/evaluation/` | Recall@k, MRR, groundedness |
| `src/config/` | Structured `RagSettings` from env |
| `src/cli/` | `rag-ask` entrypoint |

## Requirements

- Python ≥ 3.10

## Quickstart

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -U pip
pip install -e ".[dev]"
```

Create a `.env` in the repo root (never commit it):

| Variable | Required | Purpose |
| --- | --- | --- |
| `OPENAI_API_KEY` | for live generation | API key |
| `OPENAI_BASE_URL` | optional | OpenAI-compatible endpoint |
| `OPENAI_MODEL` | optional | default `gpt-4o-mini` |
| `RAG_RETRIEVER_MODE` | optional | `hybrid` (default), `bm25`, or `dense` |
| `RAG_ENABLE_RERANK` | optional | `true` to enable lexical rerank |

```bash
# Hybrid retrieve + generate
rag-ask --question "什么是拓扑排序？" --language zh

# Inspect retrieval + assembled prompt without calling the model
rag-ask --question "What is topological sorting?" --dry-run --debug

# Force BM25-only or dense-only
rag-ask --question "..." --retriever bm25 --dry-run
rag-ask --question "..." --retriever dense --dry-run --rerank
```

Equivalent module entry:

```bash
python -m src.cli --question "What is memoization?" --dry-run
```

Offline demos and tests use `HashEmbeddingProvider` (deterministic feature hashing). For production quality, wire `OpenAIEmbeddingProvider` with a real embedding model.

## Evaluation

```bash
python -m pytest tests/evaluation -q
```

The harness (`src/evaluation/`) scores:

- **Recall@k** / **MRR** against labeled relevant `chunk_id`s
- **Groundedness** — every `[n]` citation in the answer must map to a retrieved hit

All evaluation tests run with `FakeLLMProvider` and hash embeddings — **no API keys required**.

## Development

```bash
python -m pytest
python -m pytest --cov=src --cov-report=term-missing
```

Preview scripts (optional):

```bash
python scripts/retrieve_augment_preview.py --query "fibonacci" --question "What is memoization?"
python scripts/export_kb_preview.py
```

## Knowledge base

`knowledge_base/` holds Markdown notes used as the corpus. Large binaries (images, PDFs, asset folders) are gitignored; they are not ingested by the Markdown loader.

## License / status

Portfolio / practice project. Version `0.2.0` — hybrid retrieval + eval harness.
