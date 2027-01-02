"""CLI runner for the 120+ case strict deterministic evaluation suite."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.embeddings.factory import create_embedding_provider
from src.evaluation.strict_harness import (
    load_strict_eval_dataset,
    run_strict_eval,
    summarize_strict_records,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run strict deterministic evaluation using StrictEvalCase across sample_corpus, knowledge_base, and custom_pdf.",
    )
    parser.add_argument("--dataset", default="eval/strict_eval_dataset.json")
    parser.add_argument("--mode", default="extractive", choices=("extractive", "llm", "ollama", "auto"))
    parser.add_argument("--split", default="all", choices=("all", "dev", "test"))
    parser.add_argument("--corpus", default="all", choices=("all", "sample_corpus", "knowledge_base", "custom_pdf"))
    parser.add_argument("--embedding-provider", default="bge-m3", choices=("bge-m3", "qwen3", "fastembed", "hash"))
    parser.add_argument("--json-out", default="eval/strict_eval_results.json")
    parser.add_argument("--index-cache-dir", default="", help="Optional persistent directory for corpus indexes to avoid re-embedding.")
    parser.add_argument("--include-failures", action="store_true", help="Include per-case failure diagnostics in JSON output.")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    entries = load_strict_eval_dataset(repo_root / args.dataset)
    if args.split != "all":
        entries = [e for e in entries if e.split == args.split]
    if args.corpus != "all":
        entries = [e for e in entries if e.case.corpus == args.corpus]

    llm_backend = {"extractive": "local", "llm": "ollama", "ollama": "ollama", "auto": "auto"}[args.mode]
    provider = create_embedding_provider(args.embedding_provider)

    needed_corpora = {e.case.corpus for e in entries}
    cache_root = Path(args.index_cache_dir).expanduser().resolve() if args.index_cache_dir else None
    tmp_ctx = tempfile.TemporaryDirectory() if cache_root is None else None
    try:
        tmp_path = Path(tmp_ctx.name) if tmp_ctx is not None else cache_root
        assert tmp_path is not None
        tmp_path.mkdir(parents=True, exist_ok=True)
        clients: dict[str, TestClient] = {}
        if "sample_corpus" in needed_corpora:
            clients["sample_corpus"] = TestClient(
                create_app(
                    kb_dir=repo_root / "sample_corpus",
                    index_dir=tmp_path / "idx_sample",
                    embedding_provider=provider,
                )
            )
        if "knowledge_base" in needed_corpora:
            clients["knowledge_base"] = TestClient(
                create_app(
                    kb_dir=repo_root / "knowledge_base",
                    index_dir=tmp_path / "idx_kb",
                    embedding_provider=provider,
                )
            )
        if "custom_pdf" in needed_corpora:
            pdf_dir = tmp_path / "custom_pdf_kb"
            pdf_dir.mkdir(exist_ok=True)
            shutil.copy2(
                repo_root / "eval" / "fixtures" / "custom_engineering_handbook.pdf",
                pdf_dir / "custom_engineering_handbook.pdf",
            )
            clients["custom_pdf"] = TestClient(
                create_app(
                    kb_dir=pdf_dir,
                    index_dir=tmp_path / "idx_pdf",
                    embedding_provider=provider,
                )
            )

        records = run_strict_eval(entries, clients, llm_backend=llm_backend)
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

    def _strip_failures(d: dict) -> dict:
        return {k: v for k, v in d.items() if k != "failures"}

    overall = summarize_strict_records(records)
    dev_recs = [r for r in records if r["entry"].split == "dev"]
    test_recs = [r for r in records if r["entry"].split == "test"]
    by_corpus = {
        c: _strip_failures(summarize_strict_records([r for r in records if r["entry"].case.corpus == c]))
        for c in sorted(needed_corpora)
    }

    report = {
        "mode": args.mode,
        "llm_backend": llm_backend,
        "embedding_provider": args.embedding_provider,
        "dataset": args.dataset,
        "overall": _strip_failures(overall),
        "dev": _strip_failures(summarize_strict_records(dev_recs)) if dev_recs else None,
        "test": _strip_failures(summarize_strict_records(test_recs)) if test_recs else None,
        "by_corpus": by_corpus,
        **({"failures": overall["failures"]} if args.include_failures else {}),
    }

    out_path = repo_root / args.json_out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"\nSaved strict eval report to {out_path} ({len(overall['failures'])} failures out of {overall['cases']} cases)")


if __name__ == "__main__":
    main()
