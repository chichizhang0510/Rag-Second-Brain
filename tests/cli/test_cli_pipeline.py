from pathlib import Path
from unittest.mock import MagicMock, patch

from src.augment.types import Citation
from src.cli.context import AskContext
from src.cli.pipeline import run_ask
from src.retrieve.types import RetrievalHit


def test_run_ask_empty_question_returns_1(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    ctx = AskContext(
        kb_dir=kb,
        query="q",
        question="",
        top_k=5,
        language="en",
        model=None,
        temperature=None,
        max_tokens=None,
        debug=False,
        dry_run=True,
    )
    assert run_ask(ctx) == 1


def test_run_ask_invalid_kb_dir(tmp_path: Path) -> None:
    bad = tmp_path / "nope"
    ctx = AskContext(
        kb_dir=bad,
        query="q",
        question="q",
        top_k=5,
        language="en",
        model=None,
        temperature=None,
        max_tokens=None,
        debug=False,
        dry_run=True,
    )
    assert run_ask(ctx) == 2


@patch(
    "src.cli.pipeline.build_augmented",
    return_value=(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "assembled prompt"},
        ],
        [],
    ),
)
@patch("src.cli.pipeline.retrieve_from_index", return_value=[])
@patch("src.cli.pipeline.ChunkIndex.from_directory")
def test_run_ask_dry_run_prints_messages(
    _idx: MagicMock,
    _rv: MagicMock,
    _bm: MagicMock,
    tmp_path: Path,
    capsys,
) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    ctx = AskContext(
        kb_dir=kb,
        query="q",
        question="q",
        top_k=3,
        language="en",
        model=None,
        temperature=None,
        max_tokens=None,
        debug=False,
        dry_run=True,
        retriever="bm25",
    )
    assert run_ask(ctx) == 0
    out = capsys.readouterr().out
    assert "--- system ---" in out
    assert "assembled prompt" in out



@patch("src.cli.pipeline.generate_answer", return_value="  ok  ")
@patch(
    "src.cli.pipeline.build_augmented",
    return_value=(
        [{"role": "user", "content": "x"}],
        [Citation(index=1, chunk_id="c1", source="src.md", heading_path="/a/b")],
    ),
)
@patch(
    "src.cli.pipeline.retrieve_from_index",
    return_value=[
        RetrievalHit(
            chunk_id="c1",
            source="src.md",
            heading="h",
            heading_path="/a/b",
            text="body",
            score=0.42,
            channels=("bm25",),
        ),
    ],
)
@patch("src.cli.pipeline.ChunkIndex.from_directory")
def test_run_ask_debug_and_llm_path(
    _idx: MagicMock,
    _rv: MagicMock,
    _bm: MagicMock,
    _ga: MagicMock,
    tmp_path: Path,
    capsys,
) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    ctx = AskContext(
        kb_dir=kb,
        query="q",
        question="why?",
        top_k=2,
        language="en",
        model="gpt-test",
        temperature=0.1,
        max_tokens=16,
        debug=True,
        dry_run=False,
        retriever="bm25",
    )
    assert run_ask(ctx) == 0
    captured = capsys.readouterr()
    assert "hits: 1" in captured.err
    assert "score=" in captured.err
    assert captured.out.strip() == "ok"
    _ga.assert_called_once()
