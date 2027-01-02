"""Unified modern CLI: rag index | ask | search | chat | eval | serve | stats."""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from pathlib import Path

from src.augment.builder import build_augmented
from src.augment.citations import renumber_citations, verify_citations
from src.augment.sanitize import clean_text_for_display
from src.augment.types import AugmentOptions
from src.config.settings import get_settings
from src.embeddings.factory import create_embedding_provider
from src.embeddings.protocol import EmbeddingProvider
from src.evaluation.harness import load_eval_cases, run_eval
from src.index.corpus import ChunkIndex
from src.index.store import PersistentIndexStore
from src.ingest.pipeline import SUPPORTED_EXTENSIONS, count_unsupported_files
from src.llm_client.exceptions import LLMClientError, LLMConfigurationError
from src.llm_client.factory import create_llm_provider
from src.llm_client.local_extractive import LocalExtractiveLLM
from src.retrieve.followup import resolve_followup_query
from src.retrieve.pipeline import retrieve_from_index
from src.retrieve.types import RetrievalConfig, RetrievalFilter

_VALID_FILE_TYPES = frozenset({"md", "pdf", "txt"})


def _default_kb(repo_root: Path) -> Path:
    sample = repo_root / "sample_corpus"
    kb = repo_root / "knowledge_base"
    return sample if sample.is_dir() else kb


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _format_location(rel_path: str, source: str, file_type: str, start_line: int, end_line: int, page: int | None) -> str:
    path_label = rel_path or source
    if file_type == "pdf" and page is not None:
        return f"{path_label} (Page {page})"
    if start_line > 0 and end_line >= start_line:
        return f"{path_label}:L{start_line}-L{end_line}"
    return path_label


def _validate_query_args(*, text: str, label: str, top_k: int, file_types: list[str]) -> str | None:
    if not text.strip():
        return f"{label} must not be empty."
    if top_k <= 0:
        return f"--top-k must be a positive integer (got {top_k})."
    bad_types = [ft for ft in file_types if ft.lower().lstrip(".") not in _VALID_FILE_TYPES]
    if bad_types:
        valid = ", ".join(sorted(_VALID_FILE_TYPES))
        return f"Invalid --file-type value(s): {', '.join(bad_types)}. Valid values: {valid}."
    return None


def _resolve_embedding_args(args: argparse.Namespace) -> tuple[str, str | None]:
    settings = get_settings()
    provider_name = args.embedding_provider or settings.embedding_provider
    model = args.embedding_model if args.embedding_model is not None else settings.embedding_model
    return provider_name, model


def _warn_unknown_tags(index: ChunkIndex, requested_tags: list[str]) -> None:
    if not requested_tags:
        return
    known = {t.lower() for c in index.chunks for t in c.tags}
    unknown = [t for t in requested_tags if t.lower() not in known]
    if unknown:
        hint = f" Known tags: {', '.join(sorted(known))}" if known else " This index has no tagged documents."
        print(f"Note: tag(s) not found in index: {', '.join(unknown)}.{hint}", file=sys.stderr)


def _cmd_index(args: argparse.Namespace) -> int:
    settings = get_settings()
    kb_dir = Path(args.kb_dir).expanduser().resolve()
    index_dir = Path(args.index_dir).expanduser().resolve()
    if not kb_dir.is_dir():
        print(f"Error: knowledge base directory not found: {kb_dir}", file=sys.stderr)
        return 1
    provider_name, model = _resolve_embedding_args(args)
    provider = create_embedding_provider(provider_name, model=model)
    model_id = f"{provider_name}:{model or provider.dim}"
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
    if stats.skipped_files:
        print(f"  skipped: {len(stats.skipped_files)} unreadable file(s):", file=sys.stderr)
        for sf in stats.skipped_files:
            print(f"    - {sf.rel_path}: {sf.reason}", file=sys.stderr)
    if stats.encoding_warnings:
        print(f"  encoding warnings: {len(stats.encoding_warnings)} non-UTF-8 file(s):", file=sys.stderr)
        for ew in stats.encoding_warnings:
            print(f"    - {ew.rel_path}: {ew.warning}", file=sys.stderr)
    if stats.total_chunks == 0:
        exts = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        unsupported = count_unsupported_files(kb_dir)
        if unsupported > 0:
            print(f"Note: Index is empty — found {unsupported} unsupported file(s), but no supported files ({exts}) in {kb_dir}.", file=sys.stderr)
        else:
            print(f"Note: Index is empty — no supported files ({exts}) found in {kb_dir}.", file=sys.stderr)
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
        if not kb_dir.is_dir():
            raise FileNotFoundError(f"Knowledge base directory not found: {kb_dir}")
        stats = store.sync_directory(
            kb_dir,
            embedding_provider=provider,
            embedding_model_id=model_id,
            max_chunk_chars=settings.max_chunk_chars,
            overlap_chars=settings.chunk_overlap_chars,
        )
        if stats.skipped_files:
            for sf in stats.skipped_files:
                print(f"Warning: skipped unreadable file {sf.rel_path}: {sf.reason}", file=sys.stderr)
        if stats.encoding_warnings:
            for ew in stats.encoding_warnings:
                print(f"Warning: {ew.rel_path}: {ew.warning}", file=sys.stderr)
        if stats.total_chunks == 0:
            exts = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            unsupported = count_unsupported_files(kb_dir)
            if unsupported > 0:
                print(f"Note: Index is empty — found {unsupported} unsupported file(s), but no supported files ({exts}) in {kb_dir}.", file=sys.stderr)
            else:
                print(f"Note: Index is empty — no supported files ({exts}) found in {kb_dir}.", file=sys.stderr)
    return provider, store.load_index(embedding_provider=provider)


def _cmd_search(args: argparse.Namespace) -> int:
    err = _validate_query_args(
        text=args.query,
        label="Search query",
        top_k=args.top_k,
        file_types=args.file_type or [],
    )
    if err:
        print(f"Error: {err}", file=sys.stderr)
        return 2

    provider_name, model = _resolve_embedding_args(args)
    provider, index = _load_or_sync(
        Path(args.kb_dir).expanduser().resolve(),
        Path(args.index_dir).expanduser().resolve(),
        embedding_provider_name=provider_name,
        embedding_model=model,
    )
    _warn_unknown_tags(index, args.tag or [])

    filt = RetrievalFilter(
        source_contains=args.source or None,
        file_types=tuple(args.file_type or ()),
        tags=tuple(args.tag or ()),
    )
    from src.embeddings.hash_provider import HashEmbeddingProvider

    use_ce_pool = (
        args.llm in {"auto", "local"}
        and not isinstance(provider, HashEmbeddingProvider)
        and not args.rerank
    )
    fetch_k = max(args.top_k, 14 if len(index) > 100 else 8) if use_ce_pool else args.top_k
    cfg = RetrievalConfig(
        top_k=fetch_k,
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
        loc = _format_location(h.rel_path, h.source, h.file_type, h.start_line, h.end_line, h.page)
        snippet = clean_text_for_display(h.text, max_chars=180).replace("\n", " ")
        print(f"[{i}] {loc} > {h.heading} ({'+'.join(h.channels)}, score={h.score:.4f})")
        print(f"    {snippet}")
    return 0


def _run_ask_once(
    question: str,
    *,
    index: ChunkIndex,
    provider: EmbeddingProvider,
    args: argparse.Namespace,
    history: list[tuple[str, str]] | None = None,
) -> tuple[int, str]:
    if len(index) == 0:
        lang = args.language or ("zh" if _has_cjk(question) else "en")
        exts = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        if lang == "zh":
            print(f"当前知识库索引为空（未找到受支持的 {exts} 文件）。请添加笔记后运行 'rag index'。")
        else:
            print(f"The knowledge base index is empty — no supported files ({exts}) were indexed. Add notes and run 'rag index'.")
        return 0, ""

    settings = get_settings()
    filt = RetrievalFilter(
        source_contains=getattr(args, "source", None) or None,
        file_types=tuple(getattr(args, "file_type", None) or ()),
        tags=tuple(getattr(args, "tag", None) or ()),
    )
    cfg = RetrievalConfig(
        top_k=args.top_k,
        mode=args.mode,
        enable_rerank=args.rerank,
        rerank_backend=args.rerank_backend,
        filter=None if filt.is_empty() else filt,
    )
    effective_question = resolve_followup_query(question, history or [])
    t0 = time.perf_counter()
    hits = retrieve_from_index(effective_question, index, cfg, embedding_provider=provider)
    ret_ms = (time.perf_counter() - t0) * 1000.0

    lang = args.language or ("zh" if _has_cjk(question) else "en")
    messages, citations = build_augmented(hits, effective_question, AugmentOptions(language=lang))
    if getattr(args, "dry_run", False):
        for m in messages:
            print(f"--- {m['role']} ---\n{m['content']}\n")
        return 0, ""

    backend_name, llm = create_llm_provider(
        args.llm,
        settings=settings,
        embedding_provider=provider,
    )
    answer = llm.generate(messages)
    raw_passage_scores = llm.last_passage_scores if isinstance(llm, LocalExtractiveLLM) else {}
    score_order = (
        sorted(range(1, len(citations) + 1), key=lambda i: raw_passage_scores.get(i, 0.0), reverse=True)
        if raw_passage_scores
        else None
    )
    answer, new_order = renumber_citations(answer, len(citations), score_order=score_order)
    kept_order = new_order[: args.top_k]
    hits = [hits[i - 1] for i in kept_order]
    citations = [citations[i - 1] for i in kept_order]
    ver = verify_citations(answer, num_sources=len(citations))
    strength = (
        llm.last_evidence_strength
        if isinstance(llm, LocalExtractiveLLM)
        else ("none" if ver.is_abstention else "high")
    )

    print(answer)
    if ver.is_abstention:
        print(
            f"\n--- Status: abstained (backend={backend_name}, retrieval={ret_ms:.1f}ms, "
            f"checked={len(citations)} passage(s) — insufficient evidence) ---"
        )
    else:
        print(
            f"\n--- Sources ({len(citations)}, backend={backend_name}, retrieval={ret_ms:.1f}ms, "
            f"evidence={strength}) ---"
        )
        for disp_idx, (c, h) in enumerate(zip(citations, hits, strict=True), start=1):
            loc = _format_location(c.rel_path, c.source, h.file_type, c.start_line, c.end_line, h.page)
            print(f"  [{disp_idx}] {loc} > {h.heading} ({'+'.join(h.channels)})")
    return 0, ("" if ver.is_abstention else answer)


def _cmd_ask(args: argparse.Namespace) -> int:
    err = _validate_query_args(
        text=args.question,
        label="Question",
        top_k=args.top_k,
        file_types=args.file_type or [],
    )
    if err:
        print(f"Error: {err}", file=sys.stderr)
        return 2

    provider_name, model = _resolve_embedding_args(args)
    provider, index = _load_or_sync(
        Path(args.kb_dir).expanduser().resolve(),
        Path(args.index_dir).expanduser().resolve(),
        embedding_provider_name=provider_name,
        embedding_model=model,
    )
    _warn_unknown_tags(index, args.tag or [])
    rc, _ans = _run_ask_once(args.question, index=index, provider=provider, args=args)
    return rc


def _cmd_chat(args: argparse.Namespace) -> int:
    if args.top_k <= 0:
        print(f"Error: --top-k must be a positive integer (got {args.top_k}).", file=sys.stderr)
        return 2
    kb_dir = Path(args.kb_dir).expanduser().resolve()
    index_dir = Path(args.index_dir).expanduser().resolve()
    provider_name, model = _resolve_embedding_args(args)
    provider, index = _load_or_sync(
        kb_dir,
        index_dir,
        embedding_provider_name=provider_name,
        embedding_model=model,
    )
    store = PersistentIndexStore(index_dir)
    history: list[tuple[str, str]] = []
    print(
        f"Rag-Second-Brain interactive chat ({len(index)} chunks from {kb_dir}).\n"
        "Type a question (follow-ups like 'Why?' or 'Tell me more' carry prior context), or :help for commands."
    )
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        low = line.lower()
        if low in {":q", ":quit", "exit", "quit"}:
            break
        if low in {":help", ":h", "help", "/?"}:
            print(
                "Available commands:\n"
                "  :help, :h   Show this help message\n"
                "  :clear      Reset conversation follow-up context\n"
                "  :sync       Incrementally re-index changes in the knowledge base\n"
                "  :stats      Show indexed document/chunk counts and staleness\n"
                "  :quit, :q   Exit interactive chat\n"
                "Follow-ups such as 'Why?', 'Tell me more', or pronoun references automatically carry the previous question's topic."
            )
            continue
        if low == ":clear":
            history.clear()
            print("Conversation context cleared.")
            continue
        if low == ":stats":
            docs = store.list_documents()
            stale = store.check_staleness(kb_dir)
            stale_s = (
                f"stale (+{stale.added_count} ~{stale.modified_count} -{stale.removed_count}; run :sync)"
                if stale.is_stale
                else "up to date"
            )
            print(f"KB: {kb_dir} | {len(docs)} doc(s), {len(index)} chunk(s) | status: {stale_s}")
            continue
        if low == ":sync":
            settings = get_settings()
            model_id = f"{provider_name}:{model or provider.dim}"
            stats = store.sync_directory(
                kb_dir,
                embedding_provider=provider,
                embedding_model_id=model_id,
                max_chunk_chars=settings.max_chunk_chars,
                overlap_chars=settings.chunk_overlap_chars,
            )
            index = store.load_index(embedding_provider=provider)
            print(
                f"Synced in {stats.elapsed_ms:.1f} ms "
                f"(+{stats.added_files} ~{stats.updated_files} -{stats.removed_files}, "
                f"{stats.total_chunks} chunks)."
            )
            continue
        if line.startswith(":"):
            print(f"Unknown command {line!r}. Type :help for available commands.")
            continue
        _rc, ans = _run_ask_once(line, index=index, provider=provider, args=args, history=history)
        if ans:
            history.append((resolve_followup_query(line, history), ans))
            history = history[-4:]
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    store = PersistentIndexStore(Path(args.index_dir).expanduser().resolve())
    if not store.exists():
        print("No persistent index found. Run 'rag index' first.", file=sys.stderr)
        return 1
    meta = store.get_meta()
    docs = store.list_documents()
    print(f"Index: {store.index_dir}")
    for k, v in sorted(meta.items()):
        if k in {"skipped_files_json", "encoding_warnings_json"}:
            continue
        print(f"  {k}: {v}")
    print(f"Documents ({len(docs)}):")
    for d in docs:
        tag_s = f" tags={list(d.tags)}" if d.tags else ""
        print(f"  - {d.rel_path} [{d.file_type}] chunks={d.chunk_count}{tag_s}")
    return 0


def _cmd_eval(args: argparse.Namespace) -> int:
    if args.top_k <= 0:
        print(f"Error: --top-k must be a positive integer (got {args.top_k}).", file=sys.stderr)
        return 2
    kb_dir = Path(args.kb_dir).expanduser().resolve()
    dataset_path = Path(args.dataset).expanduser().resolve()
    if not kb_dir.is_dir():
        print(f"Error: knowledge base directory not found: {kb_dir}", file=sys.stderr)
        return 1
    if not dataset_path.is_file():
        print(f"Error: benchmark dataset not found: {dataset_path}", file=sys.stderr)
        return 1
    cases = load_eval_cases(dataset_path)
    settings = get_settings()
    emb_model = args.embedding_model or settings.embedding_model

    configs: list[tuple[str, str, str | None, str, bool]] = [
        ("bm25", "hash", None, "bm25", False),
        ("hash-hybrid (baseline)", "hash", None, "hybrid", False),
        ("dense-multilingual", "fastembed", emb_model, "dense", False),
        ("hybrid-multilingual", "fastembed", emb_model, "hybrid", False),
        ("hybrid-multilingual+rerank", "fastembed", emb_model, "hybrid", True),
    ]

    reports = []
    index_cache: dict[tuple[str, str | None], tuple[EmbeddingProvider, ChunkIndex, float]] = {}

    for label, emb_kind, model_name, mode, rerank in configs:
        key = (emb_kind, model_name)
        if key not in index_cache:
            t0 = time.perf_counter()
            prov = create_embedding_provider(emb_kind, model=model_name)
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
        f"{'CiteP':>6} | {'Abst':>6} | {'X-Ling':>6} | {'Idx ms':>7} | {'p50 ms':>6} | {'p95 ms':>6}"
    )
    print(header)
    print("-" * len(header))
    summary_rows = []
    for r in reports:
        xl = [c for c in r.results if c.category == "cross_lingual"]
        xl_acc = sum(1.0 for c in xl if not c.abstained and c.recall_at_k > 0) / len(xl) if xl else 1.0
        print(
            f"{r.label:<28} | {r.mean_recall_at_1:>6.3f} | {r.mean_recall_at_3:>6.3f} | "
            f"{r.mean_recall_at_k:>6.3f} | {r.mean_mrr:>6.3f} | {r.mean_ndcg_at_k:>6.3f} | "
            f"{r.mean_citation_precision:>6.3f} | {r.abstention_accuracy:>6.3f} | "
            f"{xl_acc:>6.3f} | {r.index_ms:>7.1f} | {r.latency_p50_ms:>6.1f} | {r.latency_p95_ms:>6.1f}"
        )
        summary_rows.append(
            {
                "config": r.label,
                "cases": len(r.results),
                "recall_at_1": round(r.mean_recall_at_1, 4),
                "recall_at_3": round(r.mean_recall_at_3, 4),
                "recall_at_5": round(r.mean_recall_at_k, 4),
                "mrr": round(r.mean_mrr, 4),
                "ndcg_at_5": round(r.mean_ndcg_at_k, 4),
                "groundedness": round(r.mean_groundedness, 4),
                "citation_precision": round(r.mean_citation_precision, 4),
                "abstention_accuracy": round(r.abstention_accuracy, 4),
                "cross_lingual_accuracy": round(xl_acc, 4),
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


def _check_port_available(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from src.api.app import create_app

    if not (1 <= args.port <= 65535):
        print(
            f"Error: --port must be an integer between 1 and 65535 (got {args.port}).",
            file=sys.stderr,
        )
        return 2
    kb_dir = Path(args.kb_dir).expanduser().resolve()
    if not kb_dir.is_dir():
        print(f"Error: knowledge base directory not found: {kb_dir}", file=sys.stderr)
        return 1
    if not _check_port_available(args.host, args.port):
        alt_port = args.port + 1 if args.port < 65535 else 8001
        print(
            f"Error: Port {args.port} on {args.host} is already in use.\n"
            f"Hint: run on another port with 'rag serve --port {alt_port}', or stop the existing server.",
            file=sys.stderr,
        )
        return 1
    provider_name, model = _resolve_embedding_args(args)
    provider = create_embedding_provider(provider_name, model=model)
    model_id = f"{provider_name}:{model or provider.dim}"
    app = create_app(
        kb_dir=kb_dir,
        index_dir=Path(args.index_dir).expanduser().resolve(),
        embedding_provider=provider,
        embedding_model_id=model_id,
    )
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def build_rag_parser() -> argparse.ArgumentParser:
    settings = get_settings()
    repo_root = Path.cwd()
    default_kb = str(_default_kb(repo_root))
    default_idx = str(settings.index_dir or (repo_root / ".rag_index"))

    parser = argparse.ArgumentParser(
        prog="rag",
        description="Rag-Second-Brain: Local hybrid RAG over Markdown, PDF, and text notes.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def _add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--kb-dir", default=default_kb, help="Knowledge base directory.")
        p.add_argument("--index-dir", default=default_idx, help="Persistent index directory.")
        p.add_argument(
            "--embedding-provider",
            default=None,
            choices=("fastembed", "hash", "openai"),
            help="Embedding provider (defaults to RAG_EMBEDDING_PROVIDER or fastembed).",
        )
        p.add_argument(
            "--embedding-model",
            default=None,
            help="Embedding model ID (defaults to RAG_EMBEDDING_MODEL or multilingual MiniLM).",
        )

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
    p_ask.add_argument("--language", default=None, choices=("en", "zh"))
    p_ask.add_argument("--source", default=None)
    p_ask.add_argument("--file-type", action="append", default=[])
    p_ask.add_argument("--tag", action="append", default=[])
    p_ask.add_argument("--dry-run", action="store_true")
    p_ask.set_defaults(func=_cmd_ask)

    p_chat = sub.add_parser("chat", help="Interactive Q&A session (keeps model loaded for ~10ms queries).")
    _add_common(p_chat)
    p_chat.add_argument("--mode", default="hybrid", choices=("bm25", "dense", "hybrid"))
    p_chat.add_argument("--top-k", type=int, default=5)
    p_chat.add_argument("--rerank", action="store_true")
    p_chat.add_argument("--rerank-backend", default="cross-encoder", choices=("cross-encoder", "lexical"))
    p_chat.add_argument("--llm", default="auto", choices=("auto", "local", "ollama", "openai"))
    p_chat.add_argument("--language", default=None, choices=("en", "zh"))
    p_chat.set_defaults(func=_cmd_chat)

    p_stats = sub.add_parser("stats", help="Show persistent index metadata and document list.")
    p_stats.add_argument("--index-dir", default=default_idx)
    p_stats.set_defaults(func=_cmd_stats)

    p_eval = sub.add_parser("eval", help="Run comparative retrieval & groundedness benchmark.")
    p_eval.add_argument("--kb-dir", default=str(repo_root / "sample_corpus"))
    p_eval.add_argument("--dataset", default=str(repo_root / "eval" / "benchmark_dataset.json"))
    p_eval.add_argument("--embedding-model", default=None)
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
    try:
        return int(args.func(args))
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except LLMConfigurationError as exc:
        print(f"Error: LLM configuration issue — {exc}", file=sys.stderr)
        print("Hint: pass --llm local for zero-key local answers, or set OPENAI_API_KEY / OLLAMA_MODEL.", file=sys.stderr)
        return 1
    except LLMClientError as exc:
        print(f"Error: LLM request failed — {exc}", file=sys.stderr)
        print("Hint: check that Ollama/OpenAI is reachable, or pass --llm local.", file=sys.stderr)
        return 1
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
