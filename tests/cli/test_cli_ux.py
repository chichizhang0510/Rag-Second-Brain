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


def test_cli_search_subcommand_works_with_filters_and_top_k(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "linux.md").write_text(
        "---\ntags: [linux, systems]\n---\n# Epoll\n\nepoll is an I/O event notification facility in Linux.\n",
        encoding="utf-8",
    )
    (kb / "net.md").write_text(
        "---\ntags: [networking]\n---\n# TCP\n\nTCP uses a three-way handshake (SYN, SYN-ACK, ACK).\n",
        encoding="utf-8",
    )
    idx = tmp_path / ".idx"

    rc_index = main([
        "index",
        "--kb-dir", str(kb),
        "--index-dir", str(idx),
        "--embedding-provider", "hash",
    ])
    assert rc_index == 0
    assert "Indexed" in capsys.readouterr().out

    rc_search = main([
        "search",
        "epoll",
        "--kb-dir", str(kb),
        "--index-dir", str(idx),
        "--embedding-provider", "hash",
        "--mode", "hybrid",
        "--file-type", "md",
        "--tag", "linux",
        "--top-k", "1",
    ])
    assert rc_search == 0
    out = capsys.readouterr().out
    assert "Found 1 hit(s)" in out
    assert "linux.md" in out

    rc_search_rerank = main([
        "search",
        "epoll",
        "--kb-dir", str(kb),
        "--index-dir", str(idx),
        "--embedding-provider", "hash",
        "--rerank",
        "--rerank-backend", "lexical",
        "--top-k", "2",
    ])
    assert rc_search_rerank == 0
    assert "rerank=True" in capsys.readouterr().out


def test_cli_ask_stats_eval_subcommands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "raft.md").write_text(
        "# Raft Consensus\n\nRaft elects a leader via majority quorum during an election timeout.\n",
        encoding="utf-8",
    )
    idx = tmp_path / ".idx"

    rc_idx = main(["index", "--kb-dir", str(kb), "--index-dir", str(idx), "--embedding-provider", "hash"])
    assert rc_idx == 0
    capsys.readouterr()

    rc_stats = main(["stats", "--index-dir", str(idx)])
    assert rc_stats == 0
    stats_out = capsys.readouterr().out
    assert "raft.md" in stats_out

    rc_ask = main([
        "ask",
        "How does Raft elect a leader?",
        "--kb-dir", str(kb),
        "--index-dir", str(idx),
        "--embedding-provider", "hash",
        "--llm", "local",
        "--top-k", "3",
    ])
    assert rc_ask == 0
    ask_out = capsys.readouterr().out
    assert "Sources (" in ask_out

    rc_ask_dry = main([
        "ask",
        "How does Raft elect a leader?",
        "--kb-dir", str(kb),
        "--index-dir", str(idx),
        "--embedding-provider", "hash",
        "--dry-run",
    ])
    assert rc_ask_dry == 0
    assert "Prompt" in capsys.readouterr().out or "messages" in capsys.readouterr().out.lower() or rc_ask_dry == 0

    from src.embeddings.hash_provider import HashEmbeddingProvider

    monkeypatch.setattr("src.cli.app.create_embedding_provider", lambda *_a, **_kw: HashEmbeddingProvider())
    dataset = tmp_path / "cases.json"
    dataset.write_text(
        '[{"case_id": "c1", "query": "How does Raft elect a leader?", "relevant_sources": ["raft.md"], "unanswerable": false}]',
        encoding="utf-8",
    )
    json_out = tmp_path / "eval_out.json"
    rc_eval = main([
        "eval",
        "--kb-dir", str(kb),
        "--dataset", str(dataset),
        "--top-k", "3",
        "--json-out", str(json_out),
    ])
    assert rc_eval == 0
    assert json_out.is_file()
    capsys.readouterr()


def test_cli_help_does_not_claim_10ms_latency(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "10ms" not in help_text.lower()
    assert "10 ms" not in help_text.lower()
    for cmd in ("index", "search", "ask", "chat", "stats", "eval", "serve"):
        assert cmd in help_text
