"""Preview hybrid retrieval + augmented messages without calling an LLM."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from src.augment.builder import build_augmented
from src.augment.types import AugmentOptions
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.retrieve.pipeline import retrieve_from_directory
from src.retrieve.types import RetrievalConfig

_REPO_ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description="Preview retrieve → augment.")
    parser.add_argument("--query", required=True)
    parser.add_argument("--question", required=True)
    parser.add_argument("--kb-dir", type=Path, default=None)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--retriever", choices=("bm25", "dense", "hybrid"), default="hybrid")
    parser.add_argument("--language", choices=("zh", "en"), default="en")
    parser.add_argument("--include-score", action="store_true")
    parser.add_argument("--dump-json", action="store_true")
    args = parser.parse_args()

    kb_dir = (args.kb_dir or (_REPO_ROOT / "knowledge_base")).resolve()
    if not kb_dir.is_dir():
        raise SystemExit(f"knowledge base directory not found: {kb_dir}")

    provider = HashEmbeddingProvider() if args.retriever != "bm25" else None
    hits = retrieve_from_directory(
        args.query,
        kb_dir,
        RetrievalConfig(top_k=args.top_k, mode=args.retriever),
        embedding_provider=provider,
    )
    messages, citations = build_augmented(
        hits,
        args.question,
        AugmentOptions(language=args.language, include_score_in_context=args.include_score),
    )

    print(f"kb_dir: {kb_dir}")
    print(f"hits: {len(hits)}")
    for i, h in enumerate(hits, start=1):
        preview = (h.text[:120] + "…") if len(h.text) > 120 else h.text
        print(f"  [{i}] score={h.score:.4f} id={h.chunk_id!r} channels={h.channels}")
        print(f"      text_preview: {preview!r}")
    print(f"citations: {len(citations)}")
    print("\n--- system ---\n")
    print(messages[0]["content"])
    print("\n--- user (full) ---\n")
    print(messages[1]["content"])
    if args.dump_json:
        print("\n--- messages JSON ---\n")
        print(json.dumps(messages, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
