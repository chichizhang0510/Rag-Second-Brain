"""Strict deterministic evaluation harness using StrictEvalCase from src/contracts.py."""

from __future__ import annotations

import json
import os
import re
import statistics
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi.testclient import TestClient

from src.contracts import StrictEvalCase

_PDF_HEADER_LEAKS = (
    "Web Security and Authentication Handbook",
    "Password Hashing and API Rate Limiting",
    "JWT vs Server-Side Session Cookies",
)
_DANGLING_END_RE = re.compile(
    r"\b(?:by|of|with|to|in|for|from|at|on|and|or|the|a|an|that|which|as|into|about)\s*[.!?]?\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class StrictEvalEntry:
    case: StrictEvalCase
    split: Literal["dev", "test"]
    category: str  # in_corpus | cross_lingual | followup | multi_part | abstention


@dataclass(frozen=True, slots=True)
class StrictGradeResult:
    case_id: str
    passed: bool
    reasons: tuple[str, ...]
    facts_matched: int
    facts_total: int
    source_matched: bool
    forbidden_hit: tuple[str, ...]
    followup_repeated: bool
    pdf_header_leak: bool
    fragment: bool


def load_strict_eval_dataset(path: Path) -> list[StrictEvalEntry]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    entries: list[StrictEvalEntry] = []
    for item in raw:
        case = StrictEvalCase(
            case_id=str(item["case_id"]),
            corpus=item["corpus"],
            turns=tuple(str(t) for t in item["turns"]),
            must_abstain=bool(item["must_abstain"]),
            required_facts=tuple(str(f) for f in item.get("required_facts", [])),
            forbidden_claims=tuple(str(f) for f in item.get("forbidden_claims", [])),
            expected_sources=tuple(str(s) for s in item.get("expected_sources", [])),
        )
        entries.append(
            StrictEvalEntry(
                case=case,
                split=item["split"],
                category=str(item["category"]),
            )
        )
    return entries


def _fact_satisfied(answer_lower: str, fact_spec: str) -> bool:
    """A fact_spec is pipe-separated aliases (e.g. 'dist[i][i] < 0|negative diagonal|对角线小于0').
    Any alias satisfies that single atomic fact; ALL atomic facts in required_facts must be satisfied."""
    aliases = [a.strip().lower() for a in fact_spec.split("|") if a.strip()]
    return any(alias in answer_lower for alias in aliases)


def _token_jaccard(a: str, b: str) -> float:
    toks_a = set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", a.lower()))
    toks_b = set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", b.lower()))
    if not toks_a or not toks_b:
        return 0.0
    return len(toks_a & toks_b) / len(toks_a | toks_b)


def _check_expected_sources(
    expected_sources: tuple[str, ...],
    citations: list[dict[str, Any]],
    cited_indices: list[int],
) -> bool:
    if not expected_sources:
        return True
    cited_set = set(cited_indices)
    cited_objs = [c for c in citations if int(c.get("index", -1)) in cited_set]
    if not cited_objs:
        return False
    for exp in expected_sources:
        exp_low = exp.lower()
        for c in cited_objs:
            rel = str(c.get("rel_path", "")).lower()
            src = str(c.get("source", "")).lower()
            heading = str(c.get("heading_path", "")).lower()
            if exp_low in rel or exp_low in src or exp_low in heading:
                return True
    return False


def grade_strict_response(
    case: StrictEvalCase,
    response: dict[str, Any],
    *,
    previous_answer: str | None = None,
) -> StrictGradeResult:
    """Deterministically grade a response against StrictEvalCase."""
    ans = str(response.get("answer", ""))
    ans_low = ans.lower()
    abstained = bool(response.get("abstained", False))
    citations = list(response.get("citations") or [])
    cited_indices = [int(i) for i in (response.get("cited_indices") or [])]

    reasons: list[str] = []
    forbidden_hit = tuple(fc for fc in case.forbidden_claims if fc.lower() in ans_low)
    if forbidden_hit:
        reasons.append(f"forbidden_claim:{','.join(forbidden_hit)}")

    pdf_leak = any(h in ans for h in _PDF_HEADER_LEAKS)
    cleaned = re.sub(r"\[\d+\]", "", ans).strip()
    fragment = bool(_DANGLING_END_RE.search(cleaned)) and not abstained

    if case.must_abstain:
        if not abstained:
            reasons.append("missed_abstention")
        passed = abstained and not forbidden_hit
        return StrictGradeResult(
            case_id=case.case_id,
            passed=passed,
            reasons=tuple(reasons),
            facts_matched=0,
            facts_total=0,
            source_matched=True,
            forbidden_hit=forbidden_hit,
            followup_repeated=False,
            pdf_header_leak=pdf_leak,
            fragment=fragment,
        )

    if abstained:
        reasons.append("false_abstention")
        return StrictGradeResult(
            case_id=case.case_id,
            passed=False,
            reasons=tuple(reasons),
            facts_matched=0,
            facts_total=len(case.required_facts),
            source_matched=False,
            forbidden_hit=forbidden_hit,
            followup_repeated=False,
            pdf_header_leak=pdf_leak,
            fragment=fragment,
        )

    facts_matched = 0
    missing_facts: list[str] = []
    for fact in case.required_facts:
        if _fact_satisfied(ans_low, fact):
            facts_matched += 1
        else:
            missing_facts.append(fact.split("|")[0])
    if missing_facts:
        reasons.append(f"missing_facts:{';'.join(missing_facts[:3])}")

    source_matched = _check_expected_sources(case.expected_sources, citations, cited_indices)
    if not source_matched:
        reasons.append("wrong_source_citation")

    followup_repeated = False
    if len(case.turns) >= 2 and previous_answer:
        if ans.strip() == previous_answer.strip() or _token_jaccard(ans, previous_answer) >= 0.85:
            followup_repeated = True
            reasons.append("followup_repeated_previous_answer")

    passed = (
        not missing_facts
        and source_matched
        and not forbidden_hit
        and not followup_repeated
    )
    return StrictGradeResult(
        case_id=case.case_id,
        passed=passed,
        reasons=tuple(reasons),
        facts_matched=facts_matched,
        facts_total=len(case.required_facts),
        source_matched=source_matched,
        forbidden_hit=forbidden_hit,
        followup_repeated=followup_repeated,
        pdf_header_leak=pdf_leak,
        fragment=fragment,
    )


def _rss_mb() -> float:
    try:
        with open(f"/proc/{os.getpid()}/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 1)
    except OSError:
        pass
    try:
        import resource
        import sys

        ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS returns bytes; Linux returns KiB
        return round(ru / (1024.0 * 1024.0) if sys.platform == "darwin" else ru / 1024.0, 1)
    except Exception:
        return 0.0


def run_strict_eval(
    entries: list[StrictEvalEntry],
    clients: dict[str, TestClient],
    *,
    llm_backend: str = "local",
) -> list[dict[str, Any]]:
    """Run all entries against per-corpus TestClient instances."""
    records: list[dict[str, Any]] = []
    for entry in entries:
        case = entry.case
        client = clients[case.corpus]
        history: list[dict[str, Any]] = []
        prev_ans: str | None = None
        last_resp: dict[str, Any] = {}
        last_ms = 0.0
        for turn_q in case.turns:
            t0 = time.perf_counter()
            r = client.post(
                "/api/query",
                json={
                    "question": turn_q,
                    "top_k": 5,
                    "llm_backend": llm_backend,
                    "history": history[-3:],
                },
            )
            last_ms = (time.perf_counter() - t0) * 1000.0
            last_resp = r.json()
            if len(case.turns) >= 2 and turn_q != case.turns[-1]:
                prev_ans = str(last_resp.get("answer", ""))
                cits = last_resp.get("citations") or []
                cited_cits = [c for c in cits if c.get("cited")] or cits[:2]
                heading_path = str(cited_cits[0].get("heading_path", "")) if cited_cits else ""
                cited_paths = list(dict.fromkeys(str(c.get("rel_path", "")) for c in cited_cits if c.get("rel_path")))
                history.append({
                    "question": turn_q,
                    "answer": prev_ans,
                    "heading_path": heading_path,
                    "cited_paths": cited_paths,
                })

        grade = grade_strict_response(case, last_resp, previous_answer=prev_ans)
        records.append({
            "entry": entry,
            "resp": last_resp,
            "grade": grade,
            "ms": last_ms,
        })
    return records


def summarize_strict_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(records)
    if total == 0:
        return {"cases": 0, "overall_pass_rate": 0.0}

    passed = sum(1 for r in records if r["grade"].passed)
    abstain_recs = [r for r in records if r["entry"].case.must_abstain]
    answerable_recs = [r for r in records if not r["entry"].case.must_abstain]

    tp_abs = sum(1 for r in abstain_recs if bool(r["resp"].get("abstained")))
    fn_abs = len(abstain_recs) - tp_abs
    fp_abs = sum(1 for r in answerable_recs if bool(r["resp"].get("abstained")))
    tn_abs = len(answerable_recs) - fp_abs

    source_ok = sum(1 for r in answerable_recs if r["grade"].source_matched)
    facts_matched = sum(r["grade"].facts_matched for r in answerable_recs)
    facts_total = sum(r["grade"].facts_total for r in answerable_recs)
    pdf_leaks = sum(1 for r in records if r["grade"].pdf_header_leak)
    fragments = sum(1 for r in records if r["grade"].fragment)

    by_category: dict[str, dict[str, Any]] = {}
    for cat in sorted({r["entry"].category for r in records}):
        cat_recs = [r for r in records if r["entry"].category == cat]
        cat_pass = sum(1 for r in cat_recs if r["grade"].passed)
        by_category[cat] = {
            "cases": len(cat_recs),
            "passed": cat_pass,
            "pass_rate": round(cat_pass / len(cat_recs), 4),
        }

    latencies = sorted(r["ms"] for r in records)
    p50 = round(statistics.median(latencies), 1)
    p95 = round(latencies[min(len(latencies) - 1, int(0.95 * len(latencies)))], 1)

    failures = [
        {
            "case_id": r["entry"].case.case_id,
            "corpus": r["entry"].case.corpus,
            "category": r["entry"].category,
            "reasons": list(r["grade"].reasons),
            "question": r["entry"].case.turns[-1],
            "answer_preview": str(r["resp"].get("answer", ""))[:120],
        }
        for r in records
        if not r["grade"].passed
    ]

    return {
        "cases": total,
        "passed": passed,
        "overall_pass_rate": round(passed / total, 4),
        "answerable_cases": len(answerable_recs),
        "abstain_cases": len(abstain_recs),
        "false_abstention_rate": round(fp_abs / max(1, len(answerable_recs)), 4),
        "false_answer_rate": round(fn_abs / max(1, len(abstain_recs)), 4),
        "abstention_accuracy": round((tp_abs + tn_abs) / total, 4),
        "source_citation_accuracy": round(source_ok / max(1, len(answerable_recs)), 4),
        "fact_coverage_rate": round(facts_matched / max(1, facts_total), 4),
        "by_category": by_category,
        "pdf_header_leaks": pdf_leaks,
        "fragments": fragments,
        "latency_p50_ms": p50,
        "latency_p95_ms": p95,
        "rss_mb": _rss_mb(),
        "failures": failures,
    }
