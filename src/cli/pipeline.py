"""Ask pipeline: index → hybrid retrieve → augment → generate."""

from __future__ import annotations

import sys

from src.augment.builder import build_augmented
from src.augment.types import AugmentOptions
from src.cli.context import AskContext
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.index.corpus import ChunkIndex
from src.llm_client import generate_answer
from src.retrieve.pipeline import retrieve_from_index
from src.retrieve.types import RetrievalConfig


def _eprint(*parts: object) -> None:
    print(*parts, file=sys.stderr)


def run_ask(ctx: AskContext) -> int:
    if not ctx.question:
        _eprint("empty --question after strip")
        return 1
    if not ctx.kb_dir.is_dir():
        _eprint(f"knowledge base not found or not a directory: {ctx.kb_dir}")
        return 2

    embedding_provider = None
    if ctx.retriever in {"dense", "hybrid"}:
        embedding_provider = HashEmbeddingProvider()

    index = ChunkIndex.from_directory(
        ctx.kb_dir,
        embedding_provider=embedding_provider,
    )
    config = RetrievalConfig(
        top_k=ctx.top_k,
        mode=ctx.retriever,
        fusion_k=ctx.fusion_k,
        rrf_k=ctx.rrf_k,
        enable_rerank=ctx.enable_rerank,
    )
    hits = retrieve_from_index(
        ctx.query,
        index,
        config,
        embedding_provider=embedding_provider,
    )

    if ctx.debug:
        _eprint(f"hits: {len(hits)} mode={ctx.retriever}")
        for i, h in enumerate(hits, start=1):
            _eprint(
                f"[{i}] score={h.score:.4f} source={h.source!r} "
                f"path={h.heading_path!r} chunk_id={h.chunk_id!r} "
                f"channels={h.channels}",
            )

    messages, citations = build_augmented(
        hits,
        ctx.question,
        AugmentOptions(language=ctx.language),
    )
    if ctx.debug:
        _eprint(f"citations: {len(citations)}")

    if ctx.dry_run:
        _eprint(f"dry-run: skipped LLM call, {len(messages)} message(s).")
        for msg in messages:
            role = msg.get("role", "?")
            print(f"--- {role} ---")
            print(msg.get("content", ""))
            print()
        return 0

    answer = generate_answer(
        messages,
        model=ctx.model,
        temperature=ctx.temperature,
        max_tokens=ctx.max_tokens,
    )
    print(answer)
    return 0
