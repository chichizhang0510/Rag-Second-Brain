"""Unit tests for the StrictEvalCase deterministic evaluation harness."""

from __future__ import annotations

from pathlib import Path

from src.contracts import StrictEvalCase
from src.evaluation.strict_harness import (
    grade_strict_response,
    load_strict_eval_dataset,
)


def test_strict_dataset_has_120_plus_cases_across_three_corpora_and_isolated_splits() -> None:
    repo_root = Path(__file__).resolve().parent.parent.parent
    entries = load_strict_eval_dataset(repo_root / "eval" / "strict_eval_dataset.json")
    assert len(entries) >= 120

    corpora = {e.case.corpus for e in entries}
    assert corpora == {"sample_corpus", "knowledge_base", "custom_pdf"}

    splits = {e.split for e in entries}
    assert splits == {"dev", "test"}

    ids = [e.case.case_id for e in entries]
    assert len(ids) == len(set(ids))

    dev_qs = {e.case.turns[-1].strip().lower() for e in entries if e.split == "dev"}
    test_qs = {e.case.turns[-1].strip().lower() for e in entries if e.split == "test"}
    assert dev_qs.isdisjoint(test_qs)

    assert any(len(e.case.turns) >= 2 for e in entries)
    assert any(e.category == "multi_part" for e in entries)
    assert any(e.case.must_abstain for e in entries)


def test_strict_grader_requires_all_facts_not_any_single_keyword() -> None:
    case = StrictEvalCase(
        case_id="t1",
        corpus="custom_pdf",
        turns=("What are the P0 ack and mitigation SLAs?",),
        must_abstain=False,
        required_facts=("15 minutes", "60 minutes"),
        forbidden_claims=("24 hours",),
        expected_sources=("custom_engineering_handbook.pdf",),
    )
    cit = [{"index": 1, "rel_path": "custom_engineering_handbook.pdf", "heading_path": "Page 1"}]

    # Only 1 of 2 required facts -> MUST FAIL
    partial = grade_strict_response(
        case,
        {"answer": "Acknowledge within 15 minutes. [1]", "abstained": False, "citations": cit, "cited_indices": [1]},
    )
    assert not partial.passed
    assert partial.facts_matched == 1 and partial.facts_total == 2

    # Both facts + right source -> PASS
    full = grade_strict_response(
        case,
        {"answer": "Acknowledge within 15 minutes and mitigate within 60 minutes. [1]", "abstained": False, "citations": cit, "cited_indices": [1]},
    )
    assert full.passed

    # Forbidden claim present -> FAIL
    forbid = grade_strict_response(
        case,
        {"answer": "15 minutes, 60 minutes, and 24 hours. [1]", "abstained": False, "citations": cit, "cited_indices": [1]},
    )
    assert not forbid.passed
    assert "24 hours" in forbid.forbidden_hit

    # Wrong cited source -> FAIL
    wrong_src = grade_strict_response(
        case,
        {
            "answer": "Acknowledge within 15 minutes and mitigate within 60 minutes. [1]",
            "abstained": False,
            "citations": [{"index": 1, "rel_path": "other.md", "heading_path": "Other"}],
            "cited_indices": [1],
        },
    )
    assert not wrong_src.passed
    assert not wrong_src.source_matched


def test_strict_grader_rejects_repeated_followup_answer() -> None:
    case = StrictEvalCase(
        case_id="f1",
        corpus="sample_corpus",
        turns=("What is a mutex?", "What about a spinlock?"),
        must_abstain=False,
        required_facts=("spinlock", "busy-wait"),
        forbidden_claims=(),
        expected_sources=("04_operating_systems.md",),
    )
    cit = [{"index": 1, "rel_path": "04_operating_systems.md", "heading_path": "Sync"}]
    prev = "A mutex sleeps while a spinlock busy-waits on short locks. [1]"
    res = grade_strict_response(
        case,
        {"answer": prev, "abstained": False, "citations": cit, "cited_indices": [1]},
        previous_answer=prev,
    )
    assert not res.passed
    assert res.followup_repeated


def test_readme_benchmark_table_matches_benchmark_results_json() -> None:
    import json

    from src.evaluation.benchmark_format import render_benchmark_markdown_table

    repo_root = Path(__file__).resolve().parent.parent.parent
    rows = json.loads((repo_root / "eval" / "benchmark_results.json").read_text(encoding="utf-8"))
    expected_table = render_benchmark_markdown_table(rows)
    readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
    assert expected_table in readme_text
