"""Unified modern CLI: rag index | ask | search | eval | serve | stats."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from src.augment.builder import build_augmented
from src.augment.citations import verify_citations
from src.augment.types import AugmentOptions
from src.config.settings import get_settings
from src.embeddings.factory import create_embedding_provider
from src.embeddings.protocol import EmbeddingProvider
from src.evaluation.harness import load_eval_cases, run_eval
from src.index.corpus import ChunkIndex
from src.index.store import PersistentIndexStore
from src.llm_client.factory import create_llm_provider
from src.retrieve.pipeline import retrieve_from_index
from src.retrieve.types import RetrievalConfig, RetrievalFilter


def _default_kb(repo_root: Path) -> Path:
    sample = repo_root / "sample_corpus"
    kb = repo_root / "knowledge_base"
    return kb if kb.is_dir() else sample


def _cmd_index(args: argparse.Namespace) -> int:
    settings = get_settings()
    kb_dir = Path(args.kb_dir).expanduser().resolve()
    index_dir = Path(args.index_dir).expanduser().resolve()
    provider = create_embedding_provider(args.embedding_provider, model=args.embedding_model)
    model_id = f"{args.embedding_provider}:{args.embedding_model or provider.dim}"
    store = PersistentIndexStore(index_dir)
    stats = store.sync_directory(
        kb_dir,
        embedding_provider=provider,
        embedding_model_id=model_id,
        max_chunk_chars=args.max_chunk_chars or settings.max_chunk_chars,
        overlap_chars=settings.chunk_overlap_chars,
        force_rebuild=args.force,
    )
    print(
        f"Indexed {kb_dir} -> {index_dir} in {stats.elapsed_ms:.1f} ms\n"
        f"  files: +{stats.added_files} added, ~{stats.updated_files} updated, "
        f"={stats.unchanged_files} unchanged, -{stats.removed_files} removed "
        f"(total {stats.total_files})\n"
        f"  chunks: {stats.total_chunks} total ({stats.embedded_chunks} newly embedded)"
    )
    return 0


def _load_or_sync(
    kb_dir: Path,
    index_dir: Path,
    *,
    embedding_provider_name: str,
    embedding_model: str | None,
):
    settings = get_settings()
    provider = create_embedding_provider(embedding_provider_name, model=embedding_model)
    model_id = f"{embedding_provider_name}:{embedding_model or provider.dim}"
    store = PersistentIndexStore(index_dir)
    if not store.exists():
        store.sync_directory(
            kb_dir,
            embedding_provider=provider,
            embedding_model_id=model_id,
            max_chunk_chars=settings.max_chunk_chars,
            overlap_chars=settings.chunk_overlap_chars,
        )
    return provider, store.load_index(embedding_provider=provider)


def _cmd_search(args: argparse.Namespace) -> int:
    provider, index = _load_or_sync(
        Path(args.kb_dir).expanduser().resolve(),
        Path(args.index_dir).expanduser().resolve(),
        embedding_provider_name=args.embedding_provider,
        embedding_model=args.embedding_model,
    )
    filt = RetrievalFilter(
        source_contains=args.source or None,
        file_types=tuple(args.file_type or ()),
        tags=tuple(args.tag or ()),
    )
    cfg = RetrievalConfig(
        top_k=args.top_k,
        mode=args.mode,
        enable_rerank=args.rerank,
        rerank_backend=args.rerank_backend,
        filter=None if filt.is_empty() else filt,
    )
    t0 = time.perf_counter()
    hits = retrieve_from_index(args.query, index, cfg, embedding_provider=provider)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    print(f"Found {len(hits)} hit(s) in {elapsed_ms:.1f} ms [mode={args.mode}, rerank={args.rerank}]:\n")
    for i, h in enumerate(hits, start=1):
        snippet = h.text.replace("\n", " ")[:180]
        print(f"[{i}] score={h.score:.4f} ({'+'.join(h.channels)}) {h.heading_path}")
        print(f"    {snippet}...")
    return 0


def _cmd_ask(args: argparse.Namespace) -> int:
    settings = get_settings()
    provider, index = _load_or_sync(
        Path(args.kb_dir).expanduser().resolve(),
        Path(args.index_dir).expanduser().resolve(),
        embedding_provider_name=args.embedding_provider,
        embedding_model=args.embedding_model,
    )
    filt = RetrievalFilter(
        source_contains=args.source or None,
        file_types=tuple(args.file_type or ()),
        tags=tuple(args.tag or ()),
    )
    cfg = RetrievalConfig(
        top_k=args.top_k,
        mode=args.mode,
        enable_rerank=args.rerank,
        rerank_backend=args.rerank_backend,
        filter=None if filt.is_empty() else filt,
    )
    t0 = time.perf_counter()
    hits = retrieve_from_index(args.question, index, cfg, embedding_provider=provider)
    ret_ms = (time.perf_counter() - t0) * 1000.0

    messages, citations = build_augmented(hits, args.question, AugmentOptions(language=args.language))
    if args.dry_run:
        for m in messages:
            print(f"--- {m['role']} ---\n{m['content']}\n")
        return 0

    backend_name, llm = create_llm_provider(args.llm, settings=settings)
    answer = llm.generate(messages)
    ver = verify_citations(answer, num_sources=len(citations))

    print(answer)
    print(f"\n--- Sources ({len(citations)}, backend={backend_name}, retrieval={ret_ms:.1f}ms, grounded={ver.grounded}) ---")
    for c, h in zip(citations, hits, strict=True):
        print(f"  [{c.index}] {c.heading_path} (score={h.score:.4f}, {'+'.join(h.channels)})")
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    store = PersistentIndexStore(Path(args.index_dir).expanduser().resolve())
    if not store.exists():
        print("No persistent index found. Run 'rag index' first.")
        return 1
    meta = store.get_meta()
    docs = store.list_documents()
    print(f"Index: {store.index_dir}")
    for k, v in sorted(meta.items()):
        print(f"  {k}: {v}")
    print(f"Documents ({len(docs)}):")
    for d in docs:
        tag_s = f" tags={list(d.tags)}" if d.tags else ""
        print(f"  - {d.rel_path} [{d.file_type}] chunks={d.chunk_count}{tag_s}")
    return 0


def _cmd_eval(args: argparse.Namespace) -> int:
    kb_dir = Path(args.kb_dir).expanduser().resolve()
    dataset_path = Path(args.dataset).expanduser().resolve()
    cases = load_eval_cases(dataset_path)

    configs: list[tuple[str, str, str | None, str, bool]] = [
        ("bm25", "hash", None, "bm25", False),
        ("hash-hybrid (PR#1 baseline)", "hash", None, "hybrid", False),
        ("dense-bge", "fastembed", args.embedding_model, "dense", False),
        ("hybrid-bge", "fastembed", args.embedding_model, "hybrid", False),
        ("hybrid-bge+rerank", "fastembed", args.embedding_model, "hybrid", True),
    ]

    reports = []
    index_cache: dict[tuple[str, str | None], tuple[EmbeddingProvider, ChunkIndex, float]] = {}

    for label, emb_kind, emb_model, mode, rerank in configs:
        key = (emb_kind, emb_model)
        if key not in index_cache:
            t0 = time.perf_counter()
            prov = create_embedding_provider(emb_kind, model=emb_model)
            idx = ChunkIndex.from_directory(kb_dir, max_chunk_chars=1800, embedding_provider=prov)
            index_ms = (time.perf_counter() - t0) * 1000.0
            index_cache[key] = (prov, idx, index_ms)
        prov, idx, index_ms = index_cache[key]
        rcfg = RetrievalConfig(
            top_k=args.top_k,
            mode=mode,
            fusion_k=20,
            rrf_k=60,
            enable_rerank=rerank,
            rerank_backend="cross-encoder",
        )
        rep = run_eval(
            cases,
            idx,
            retrieval_config=rcfg,
            embedding_provider=prov,
            label=label,
            index_ms=index_ms,
        )
        reports.append(rep)

    header = (
        f"{'Config':<28} | {'R@1':>6} | {'R@3':>6} | {'R@5':>6} | {'MRR':>6} | {'nDCG@5':>6} | "
        f"{'CiteP':>6} | {'Abst':>6} | {'Idx ms':>7} | {'p50 ms':>6} | {'p95 ms':>6}"
    )
    print(header)
    print("-" * len(header))
    summary_rows = []
    for r in reports:
        print(
            f"{r.label:<28} | {r.mean_recall_at_1:>6.3f} | {r.mean_recall_at_3:>6.3f} | "
            f"{r.mean_recall_at_k:>6.3f} | {r.mean_mrr:>6.3f} | {r.mean_ndcg_at_k:>6.3f} | "
            f"{r.mean_citation_precision:>6.3f} | {r.abstention_accuracy:>6.3f} | "
            f"{r.index_ms:>7.1f} | {r.latency_p50_ms:>6.1f} | {r.latency_p95_ms:>6.1f}"
        )
        summary_rows.append(
            {
                "config": r.label,
                "recall_at_1": round(r.mean_recall_at_1, 4),
                "recall_at_3": round(r.mean_recall_at_3, 4),
                "recall_at_5": round(r.mean_recall_at_k, 4),
                "mrr": round(r.mean_mrr, 4),
                "ndcg_at_5": round(r.mean_ndcg_at_k, 4),
                "groundedness": round(r.mean_groundedness, 4),
                "citation_precision": round(r.mean_citation_precision, 4),
                "abstention_accuracy": round(r.abstention_accuracy, 4),
                "index_ms": round(r.index_ms, 2),
                "latency_p50_ms": round(r.latency_p50_ms, 2),
                "latency_p95_ms": round(r.latency_p95_ms, 2),
            }
        )

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary_rows, indent=2), encoding="utf-8")
        print(f"\nSaved JSON benchmark results to {out_path}")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from src.api.app import create_app

    provider = create_embedding_provider(args.embedding_provider, model=args.embedding_model)
    model_id = f"{args.embedding_provider}:{args.embedding_model or provider.dim}"
    app = create_app(
        kb_dir=Path(args.kb_dir).expanduser().resolve(),
        index_dir=Path(args.index_dir).expanduser().resolve(),
        embedding_provider=provider,
        embedding_model_id=model_id,
    )
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def build_rag_parser() -> argparse.ArgumentParser:
    repo_root = Path.cwd()
    default_kb = str(_default_kb(repo_root))
    default_idx = str(repo_root / ".rag_index")

    parser = argparse.ArgumentParser(
        prog="rag",
        description="Rag-Second-Brain: Local hybrid RAG over Markdown, PDF, and text notes.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def _add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--kb-dir", default=default_kb, help="Knowledge base directory.")
        p.add_argument("--index-dir", default=default_idx, help="Persistent index directory.")
        p.add_argument("--embedding-provider", default="fastembed", choices=("fastembed", "hash", "openai"))
        p.add_argument("--embedding-model", default="BAAI/bge-small-en-v1.5")

    p_idx = sub.add_parser("index", help="Incrementally index documents (SHA-256 content diff).")
    _add_common(p_idx)
    p_idx.add_argument("--max-chunk-chars", type=int, default=1800)
    p_idx.add_argument("--force", action="store_true", help="Force full rebuild.")
    p_idx.set_defaults(func=_cmd_index)

    p_search = sub.add_parser("search", help="Run hybrid/dense/BM25 retrieval without generation.")
    _add_common(p_search)
    p_search.add_argument("query", help="Search query.")
    p_search.add_argument("--mode", default="hybrid", choices=("bm25", "dense", "hybrid"))
    p_search.add_argument("--top-k", type=int, default=5)
    p_search.add_argument("--rerank", action="store_true")
    p_search.add_argument("--rerank-backend", default="cross-encoder", choices=("cross-encoder", "lexical"))
    p_search.add_argument("--source", default=None)
    p_search.add_argument("--file-type", action="append", default=[])
    p_search.add_argument("--tag", action="append", default=[])
    p_search.set_defaults(func=_cmd_search)

    p_ask = sub.add_parser("ask", help="Retrieve and generate a grounded answer with inline citations.")
    _add_common(p_ask)
    p_ask.add_argument("question", help="Question to answer.")
    p_ask.add_argument("--mode", default="hybrid", choices=("bm25", "dense", "hybrid"))
    p_ask.add_argument("--top-k", type=int, default=5)
    p_ask.add_argument("--rerank", action="store_true")
    p_ask.add_argument("--rerank-backend", default="cross-encoder", choices=("cross-encoder", "lexical"))
    p_ask.add_argument("--llm", default="auto", choices=("auto", "local", "ollama", "openai"))
    p_ask.add_argument("--language", default="en", choices=("en", "zh"))
    p_ask.add_argument("--source", default=None)
    p_ask.add_argument("--file-type", action="append", default=[])
    p_ask.add_argument("--tag", action="append", default=[])
    p_ask.add_argument("--dry-run", action="store_true")
    p_ask.set_defaults(func=_cmd_ask)

    p_stats = sub.add_parser("stats", help="Show persistent index metadata and document list.")
    p_stats.add_argument("--index-dir", default=default_idx)
    p_stats.set_defaults(func=_cmd_stats)

    p_eval = sub.add_parser("eval", help="Run comparative retrieval & groundedness benchmark.")
    p_eval.add_argument("--kb-dir", default=str(repo_root / "sample_corpus"))
    p_eval.add_argument("--dataset", default=str(repo_root / "eval" / "benchmark_dataset.json"))
    p_eval.add_argument("--embedding-model", default="BAAI/bge-small-en-v1.5")
    p_eval.add_argument("--top-k", type=int, default=5)
    p_eval.add_argument("--json-out", default=None)
    p_eval.set_defaults(func=_cmd_eval)

    p_serve = sub.add_parser("serve", help="Start the local FastAPI server + Web UI.")
    _add_common(p_serve)
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.set_defaults(func=_cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_rag_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
