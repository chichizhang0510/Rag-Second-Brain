"""Regression tests for CLI validation, clean error output, and default kb_dir."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.cli.app import _default_kb, main


def test_default_kb_prefers_sample_corpus(tmp_path: Path) -> None:
    (tmp_path / "sample_corpus").mkdir()
    (tmp_path / "knowledge_base").mkdir()
    assert _default_kb(tmp_path) == tmp_path / "sample_corpus"


def test_cli_rejects_empty_question_and_invalid_args(capsys: pytest.CaptureFixture[str]) -> None:
    rc_empty = main(["ask", "   "])
    assert rc_empty == 2
    assert "empty" in capsys.readouterr().err.lower()

    rc_topk = main(["search", "raft", "--top-k", "0"])
    assert rc_topk == 2
    assert "--top-k" in capsys.readouterr().err

    rc_ft = main(["search", "raft", "--file-type", "docx"])
    assert rc_ft == 2
    assert "docx" in capsys.readouterr().err


def test_cli_missing_kb_dir_prints_clean_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "does_not_exist"
    rc = main(["index", "--kb-dir", str(missing), "--index-dir", str(tmp_path / ".idx")])
    assert rc == 1
    err = capsys.readouterr().err
    assert "not found" in err.lower()
    assert "Traceback" not in err


def test_cli_missing_openai_key_prints_clean_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "a.md").write_text("# Raft\n\nRaft elects a leader via majority quorum.\n", encoding="utf-8")
    rc = main([
        "ask",
        "How does Raft elect a leader?",
        "--kb-dir", str(kb),
        "--index-dir", str(tmp_path / ".idx"),
        "--embedding-provider", "hash",
        "--llm", "openai",
    ])
    assert rc == 1
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "--llm local" in err
