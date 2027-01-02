"""Command-line argument parser for the RAG ask CLI."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import NoReturn


class _ArgParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        sys.exit(1)


def build_parser() -> argparse.ArgumentParser:
    p = _ArgParser(
        description="RAG: hybrid retrieve (BM25+dense+RRF) + augment + chat.",
    )
    p.add_argument(
        "--question",
        required=True,
        help="User question (passed to build_messages).",
    )
    p.add_argument(
        "--query",
        default=None,
        help="Retrieval query; default: same as --question.",
    )
    p.add_argument(
        "--kb-dir",
        type=Path,
        default=None,
        help="Knowledge base root; default: <repo>/knowledge_base.",
    )
    p.add_argument("--top-k", type=int, default=5)
    p.add_argument(
        "--retriever",
        choices=("bm25", "dense", "hybrid"),
        default="hybrid",
        help="Retrieval mode (default: hybrid).",
    )
    p.add_argument("--fusion-k", type=int, default=20, help="Per-channel candidate pool.")
    p.add_argument("--rrf-k", type=int, default=60, help="RRF constant k.")
    p.add_argument(
        "--rerank",
        action="store_true",
        help="Enable optional lexical rerank after fusion.",
    )
    p.add_argument("--language", choices=("zh", "en"), default="en")
    p.add_argument("--model", default=None)
    p.add_argument("--temperature", type=float, default=None)
    p.add_argument("--max-tokens", type=int, default=None)
    p.add_argument("--debug", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    return p
