"""Thin wrapper; prefer ``rag-ask`` or ``python -m src.cli``."""

from __future__ import annotations

from src.cli.main import main

if __name__ == "__main__":
    raise SystemExit(main())
