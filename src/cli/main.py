"""CLI entrypoint for rag-ask."""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

from src.cli.context import context_from_args
from src.cli.parser import build_parser
from src.cli.pipeline import run_ask
from src.llm_client.exceptions import LLMClientError, LLMConfigurationError

REPO_ROOT = Path(__file__).resolve().parents[2]


def _print_llm_error(exc: LLMClientError) -> None:
    print(str(exc), file=sys.stderr)
    detail = getattr(exc, "detail", None)
    if detail:
        print(detail, file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    try:
        ns = build_parser().parse_args(argv)
        ctx = context_from_args(ns, repo_root=REPO_ROOT)
        code = run_ask(ctx)
    except LLMConfigurationError as e:
        _print_llm_error(e)
        raise SystemExit(2) from e
    except LLMClientError as e:
        _print_llm_error(e)
        raise SystemExit(3) from e
    except SystemExit:
        raise
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        raise SystemExit(1) from e
    raise SystemExit(code)
