"""Shared pytest fixtures."""

from __future__ import annotations

import pytest

from src.config.settings import get_settings
from src.llm_client.llm import set_default_provider


@pytest.fixture(autouse=True)
def _reset_settings_and_provider() -> None:
    get_settings.cache_clear()
    set_default_provider(None)
    yield
    get_settings.cache_clear()
    set_default_provider(None)
