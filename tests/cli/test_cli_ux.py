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


def test_cli_serve_port_in_use_prints_friendly_message(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import socket

    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "note.md").write_text("# Note\n\nContent here.\n", encoding="utf-8")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        busy_port = s.getsockname()[1]
        rc = main([
            "serve",
            "--kb-dir", str(kb),
            "--index-dir", str(tmp_path / ".idx"),
            "--embedding-provider", "hash",
            "--host", "127.0.0.1",
            "--port", str(busy_port),
        ])
    assert rc == 1
    err = capsys.readouterr().err
    assert "already in use" in err
    assert "--port" in err
    assert "Traceback" not in err


def test_cli_chat_help_and_unknown_command_not_treated_as_question(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "note.md").write_text("# Raft\n\nRaft elects a leader via majority quorum.\n", encoding="utf-8")
    inputs = iter([":help", ":stats", ":bogus", ":quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = main([
        "chat",
        "--kb-dir", str(kb),
        "--index-dir", str(tmp_path / ".idx"),
        "--embedding-provider", "hash",
    ])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Available commands:" in out
    assert ":sync" in out
    assert "Unknown command" in out
    assert "Sources (" not in out


def test_cli_serve_invalid_port_prints_friendly_error(capsys: pytest.CaptureFixture[str]) -> None:
    for bad_port in ("0", "-5", "99999"):
        rc = main(["serve", "--port", bad_port])
        assert rc == 2
        err = capsys.readouterr().err
        assert "1 and 65535" in err
        assert "Traceback" not in err
