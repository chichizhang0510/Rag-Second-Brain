import pytest

from src.config.settings import get_settings


def test_get_settings_reads_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-abc")
    monkeypatch.setenv("RAG_RETRIEVER_MODE", "bm25")
    monkeypatch.setenv("RAG_TOP_K", "7")
    get_settings.cache_clear()
    s = get_settings(repo_root=tmp_path, reload=True)
    assert s.openai_api_key == "sk-abc"
    assert s.retriever_mode == "bm25"
    assert s.top_k == 7
