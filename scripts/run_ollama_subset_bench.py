"""Reproducible Ollama (qwen3:4b) balanced held-out subset benchmark + live SSE TTFT."""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from src.api.app import create_app  # noqa: E402
from src.embeddings.factory import create_embedding_provider  # noqa: E402
from src.evaluation.strict_harness import (  # noqa: E402
    _rss_mb,
    load_strict_eval_dataset,
    run_strict_eval,
    summarize_strict_records,
)
from src.generation.attribution import _META_PREAMBLE_RE  # noqa: E402


def _select_balanced_subset(entries: list) -> list:
    """Pick 9 held-out test cases (3 per corpus across in_corpus, cross_lingual/multi_part, abstention)."""
    corpus_cats = {
        "sample_corpus": ("in_corpus", "cross_lingual", "abstention"),
        "custom_pdf": ("in_corpus", "multi_part", "abstention"),
        "knowledge_base": ("in_corpus", "cross_lingual", "abstention"),
    }
    selected = []
    for corpus, cats in corpus_cats.items():
        corpus_entries = [e for e in entries if e.case.corpus == corpus and e.split == "test"]
        for cat in cats:
            cand = [e for e in corpus_entries if e.category == cat]
            if cand:
                selected.append(cand[0])
    return selected


def _measure_sse_ttft(client: TestClient, question: str, llm_backend: str) -> dict[str, float]:
    t0 = time.perf_counter()
    ttft_ms = 0.0
    delta_chunks = 0
    with client.stream(
        "POST",
        "/api/query/stream",
        json={"question": question, "top_k": 5, "history": [], "llm_backend": llm_backend},
    ) as resp:
        assert resp.status_code == 200, f"SSE failed: {resp.status_code}"
        event_type = ""
        for line in resp.iter_lines():
            if line.startswith("event:"):
                event_type = line.split(":", 1)[1].strip()
            elif line.startswith("data:") and event_type == "delta":
                delta_chunks += 1
                if ttft_ms == 0.0:
                    ttft_ms = (time.perf_counter() - t0) * 1000.0
    total_ms = (time.perf_counter() - t0) * 1000.0
    return {
        "ttft_ms": round(ttft_ms, 1),
        "total_ms": round(total_ms, 1),
        "delta_chunks": delta_chunks,
    }


def main() -> None:
    model = os.getenv("OLLAMA_MODEL", "qwen3:4b")
    disable_thinking = os.getenv("OLLAMA_DISABLE_THINKING", "false").lower() in {"1", "true", "yes"}
    cache_root = Path(os.getenv("RAG_EVAL_INDEX_CACHE", "/tmp/rag_eval_idx_bge_m3")).expanduser().resolve()
    cache_root.mkdir(parents=True, exist_ok=True)

    entries = load_strict_eval_dataset(ROOT / "eval" / "strict_eval_dataset.json")
    subset = _select_balanced_subset(entries)
    print(f"Selected {len(subset)} held-out test cases for Ollama ({model}, disable_thinking={disable_thinking}):")
    for e in subset:
        print(f"  - {e.case.case_id} ({e.case.corpus} / {e.category} / {e.split})")

    provider = create_embedding_provider("bge-m3")
    pdf_dir = cache_root / "custom_pdf_kb"
    pdf_dir.mkdir(exist_ok=True)
    shutil.copy2(
        ROOT / "eval" / "fixtures" / "custom_engineering_handbook.pdf",
        pdf_dir / "custom_engineering_handbook.pdf",
    )

    clients = {
        "sample_corpus": TestClient(
            create_app(kb_dir=ROOT / "sample_corpus", index_dir=cache_root / "idx_sample", embedding_provider=provider)
        ),
        "custom_pdf": TestClient(
            create_app(kb_dir=pdf_dir, index_dir=cache_root / "idx_pdf", embedding_provider=provider)
        ),
        "knowledge_base": TestClient(
            create_app(kb_dir=ROOT / "knowledge_base", index_dir=cache_root / "idx_kb", embedding_provider=provider)
        ),
    }

    # Warmup Ollama model in memory before timing
    _ = clients["sample_corpus"].post("/api/query", json={"question": "What is RAG?", "top_k": 5, "llm_backend": "ollama"})

    records = run_strict_eval(subset, clients, llm_backend="ollama")
    preamble_leaks = sum(
        1 for r in records if _META_PREAMBLE_RE.search(str(r["resp"].get("answer", "")))
    )

    for r in records:
        e = r["entry"]
        g = r["grade"]
        ans = str(r["resp"].get("answer", ""))
        status = "PASS" if g.passed else "FAIL"
        print(
            f"  [{status}] {e.case.case_id:14s} ({e.case.corpus:14s}/{e.category:13s}) "
            f"{r['ms']:7.1f}ms | {ans[:85]!r}"
        )

    sse_extractive = _measure_sse_ttft(clients["sample_corpus"], "What is RAG?", "local")
    sse_ollama = _measure_sse_ttft(clients["sample_corpus"], "What is RAG?", "ollama")

    overall = summarize_strict_records(records)
    by_corpus = {
        corpus: summarize_strict_records([r for r in records if r["entry"].case.corpus == corpus])
        for corpus in sorted({r["entry"].case.corpus for r in records})
    }

    report = {
        "mode": "ollama",
        "model": model,
        "ollama_disable_thinking": disable_thinking,
        "embedding_provider": "bge-m3",
        "subset_size": len(records),
        "subset_ids": [e.case.case_id for e in subset],
        "reasoning_preamble_leaks": preamble_leaks,
        "overall": overall,
        "by_corpus": by_corpus,
        "sse_ttft": {
            "extractive": sse_extractive,
            "ollama": sse_ollama,
        },
        "rss_mb": _rss_mb(),
    }

    out_path = ROOT / "eval" / "strict_eval_ollama_results.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved Ollama subset benchmark to {out_path}")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

