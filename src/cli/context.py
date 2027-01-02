"""Parsed CLI request context."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class AskContext:
    """Request context for one RAG ask run."""

    kb_dir: Path
    query: str
    question: str
    top_k: int
    language: str
    model: str | None
    temperature: float | None
    max_tokens: int | None
    debug: bool
    dry_run: bool
    retriever: str = "hybrid"
    enable_rerank: bool = False
    fusion_k: int = 20
    rrf_k: int = 60


def context_from_args(ns: argparse.Namespace, *, repo_root: Path) -> AskContext:
    kb_dir = (ns.kb_dir or (repo_root / "knowledge_base")).resolve()
    question = ns.question.strip()
    query = (ns.query or ns.question).strip()
    return AskContext(
        kb_dir=kb_dir,
        query=query,
        question=question,
        top_k=ns.top_k,
        language=ns.language,
        model=ns.model,
        temperature=ns.temperature,
        max_tokens=ns.max_tokens,
        debug=ns.debug,
        dry_run=ns.dry_run,
        retriever=getattr(ns, "retriever", "hybrid"),
        enable_rerank=bool(getattr(ns, "rerank", False)),
        fusion_k=int(getattr(ns, "fusion_k", 20)),
        rrf_k=int(getattr(ns, "rrf_k", 60)),
    )
