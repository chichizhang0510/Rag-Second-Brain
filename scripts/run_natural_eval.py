"""Reproducible natural-question dev/test evaluation over sample_corpus and knowledge_base."""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.embeddings.fastembed_provider import FastEmbedProvider
from src.llm_client import local_extractive

_PDF_HEADER_LEAKS = (
    "Web Security and Authentication Handbook",
    "Password Hashing and API Rate Limiting",
    "JWT vs Server-Side Session Cookies",
)
_DANGLING_END_RE = re.compile(
    r"\b(?:by|of|with|to|in|for|from|at|on|and|or|the|a|an|that|which|as|into|about)\s*[.!?]?\s*$",
    re.IGNORECASE,
)


def _rss_mb() -> float:
    try:
        with open(f"/proc/{os.getpid()}/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 1)
    except OSError:
        pass
    return 0.0


def run_cases(cases: list[dict], clients: dict[str, TestClient]) -> list[dict]:
    records: list[dict] = []
    for case in cases:
        client = clients[case["corpus"]]
        hist_raw = case.get("history") or []
        hist_payload = [{"question": h[0], "answer": h[1]} for h in hist_raw]
        t0 = time.perf_counter()
        resp = client.post(
            "/api/query",
            json={"question": case["question"], "top_k": 5, "history": hist_payload},
        )
        ms = (time.perf_counter() - t0) * 1000.0
        data = resp.json()
        records.append({"case": case, "resp": data, "ms": ms})
    return records


def summarize_records(records: list[dict]) -> dict:
    tp_abs = fp_abs = tn_abs = fn_abs = 0
    in_ok = in_tot = 0
    xl_ok = xl_tot = 0
    fu_ok = fu_tot = 0
    pdf_leaks = 0
    fragments = 0
    latencies: list[float] = []
    failures: list[str] = []

    for rec in records:
        case = rec["case"]
        data = rec["resp"]
        latencies.append(rec["ms"])
        abstained = bool(data["abstained"])
        ans = str(data["answer"])
        expect_abs = bool(case["expect_abstain"])
        cat = str(case["category"])

        if expect_abs:
            if abstained:
                tp_abs += 1
            else:
                fn_abs += 1
                failures.append(f"[{case['id']}] MISSED ABSTAIN: {case['question']!r} -> {ans[:110]!r}")
        else:
            if abstained:
                fp_abs += 1
                failures.append(f"[{case['id']}] FALSE ABSTAIN: {case['question']!r}")
            else:
                tn_abs += 1
                low = ans.lower()
                terms = case.get("expected_terms") or []
                matched = (not terms) or any(t.lower() in low for t in terms)
                if cat == "xling":
                    xl_tot += 1
                    if matched:
                        xl_ok += 1
                    else:
                        failures.append(f"[{case['id']}] WRONG XLING: {case['question']!r} -> {ans[:110]!r}")
                elif cat == "followup":
                    fu_tot += 1
                    if matched:
                        fu_ok += 1
                    else:
                        failures.append(f"[{case['id']}] WRONG FOLLOWUP: {case['question']!r} -> {ans[:110]!r}")
                else:
                    in_tot += 1
                    if matched:
                        in_ok += 1
                    else:
                        failures.append(f"[{case['id']}] WRONG ANSWER: {case['question']!r} -> {ans[:110]!r}")

                if any(h in ans for h in _PDF_HEADER_LEAKS):
                    pdf_leaks += 1
                    failures.append(f"[{case['id']}] PDF HEADER LEAK: {ans[:110]!r}")
                cleaned = re.sub(r"\[\d+\]", "", ans).strip()
                if _DANGLING_END_RE.search(cleaned):
                    fragments += 1
                    failures.append(f"[{case['id']}] FRAGMENT: {ans[:110]!r}")

    prec = tp_abs / max(1, tp_abs + fp_abs)
    rec_s = tp_abs / max(1, tp_abs + fn_abs)
    f1 = 2 * prec * rec_s / max(1e-9, prec + rec_s)
    abs_acc = (tp_abs + tn_abs) / max(1, tp_abs + fp_abs + tn_abs + fn_abs)
    total_pass = tp_abs + in_ok + xl_ok + fu_ok
    total_cases = len(records)
    lat_sorted = sorted(latencies)
    p50 = round(statistics.median(lat_sorted), 1) if lat_sorted else 0.0
    p95 = round(lat_sorted[min(len(lat_sorted) - 1, int(0.95 * len(lat_sorted)))], 1) if lat_sorted else 0.0

    return {
        "cases": total_cases,
        "overall_pass_rate": round(total_pass / max(1, total_cases), 4),
        "abstention_precision": round(prec, 4),
        "abstention_recall": round(rec_s, 4),
        "abstention_f1": round(f1, 4),
        "abstention_accuracy": round(abs_acc, 4),
        "in_corpus_accuracy": round(in_ok / max(1, in_tot), 4),
        "cross_lingual_accuracy": round(xl_ok / max(1, xl_tot), 4) if xl_tot else None,
        "followup_accuracy": round(fu_ok / max(1, fu_tot), 4) if fu_tot else None,
        "pdf_header_leaks": pdf_leaks,
        "fragments": fragments,
        "latency_p50_ms": p50,
        "latency_p95_ms": p95,
        "rss_mb": _rss_mb(),
        "failures": failures,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run reproducible natural-question dev/test evaluation.")
    parser.add_argument("--dataset", default="eval/natural_eval_dataset.json")
    parser.add_argument("--json-out", default="eval/natural_eval_results.json")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    cases = json.loads((repo_root / args.dataset).read_text(encoding="utf-8"))
    dev_cases = [c for c in cases if c["split"] == "dev"]
    test_cases = [c for c in cases if c["split"] == "test"]

    provider = FastEmbedProvider()
    with tempfile.TemporaryDirectory() as tmp:
        clients = {
            "sample_corpus": TestClient(
                create_app(kb_dir=repo_root / "sample_corpus", index_dir=Path(tmp) / "idx_sample", embedding_provider=provider)
            ),
            "knowledge_base": TestClient(
                create_app(kb_dir=repo_root / "knowledge_base", index_dir=Path(tmp) / "idx_kb", embedding_provider=provider)
            ),
        }
        dev_recs = run_cases(dev_cases, clients)
        test_recs = run_cases(test_cases, clients)

    dev_res = summarize_records(dev_recs)
    test_res = summarize_records(test_recs)
    test_sample = summarize_records([r for r in test_recs if r["case"]["corpus"] == "sample_corpus"])
    test_kb = summarize_records([r for r in test_recs if r["case"]["corpus"] == "knowledge_base"])

    summary = {
        "threshold": local_extractive.DEFAULT_ABSTAIN_THRESHOLD,
        "dev": {k: v for k, v in dev_res.items() if k != "failures"},
        "test": {k: v for k, v in test_res.items() if k != "failures"},
        "test_by_corpus": {
            "sample_corpus": {k: v for k, v in test_sample.items() if k != "failures"},
            "knowledge_base": {k: v for k, v in test_kb.items() if k != "failures"},
        },
    }
    out_path = repo_root / args.json_out
    out_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"\n--- DEV failures ({len(dev_res['failures'])}) ---")
    for f in dev_res["failures"]:
        print(" ", f)
    print(f"\n--- TEST failures ({len(test_res['failures'])}) ---")
    for f in test_res["failures"]:
        print(" ", f)


if __name__ == "__main__":
    main()
