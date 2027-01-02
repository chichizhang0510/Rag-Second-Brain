"""Ensure README.md benchmark tables stay synchronized with committed eval JSON reports."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_readme_matches_extractive_eval_results() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    data = json.loads((ROOT / "eval" / "strict_eval_results.json").read_text(encoding="utf-8"))

    overall = data["overall"]
    dev = data["dev"]
    test = data["test"]

    assert f"{overall['overall_pass_rate'] * 100:.1f}%" in readme
    assert f"({overall['passed']}/{overall['cases']})" in readme
    assert f"{dev['overall_pass_rate'] * 100:.1f}%" in readme
    assert f"({dev['passed']}/{dev['cases']})" in readme
    assert f"{test['overall_pass_rate'] * 100:.1f}%" in readme
    assert f"({test['passed']}/{test['cases']})" in readme
    assert f"{test['latency_p50_ms'] / 1000:.2f} s" in readme
    assert f"{test['latency_p95_ms'] / 1000:.2f} s" in readme
    assert f"{overall['rss_mb']:.1f} MB" in readme


def test_readme_matches_ollama_eval_results() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    data = json.loads((ROOT / "eval" / "strict_eval_ollama_results.json").read_text(encoding="utf-8"))

    overall = data["overall"]
    assert f"{overall['overall_pass_rate'] * 100:.1f}%" in readme
    assert f"({overall['passed']}/{overall['cases']})" in readme
    assert f"{overall['latency_p50_ms'] / 1000:.2f} s" in readme
    assert f"{overall['latency_p95_ms'] / 1000:.2f} s" in readme
    assert data["reasoning_preamble_leaks"] == 0
