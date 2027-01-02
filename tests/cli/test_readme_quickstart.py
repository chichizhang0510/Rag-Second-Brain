"""Ensure every command in the README Quick Start exists and accepts its documented arguments."""

from __future__ import annotations

import argparse
import importlib
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from src.cli.app import build_rag_parser
from src.cli.parser import build_parser

ROOT = Path(__file__).resolve().parents[2]


def _pyproject() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as f:
        return tomllib.load(f)


def _quick_start() -> str:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    match = re.search(r"^## Quick Start\s*\n(.*?)(?=^## |\Z)", readme, re.MULTILINE | re.DOTALL)
    assert match, "README has no Quick Start section"
    return match.group(1)


def _commands(section: str) -> list[list[str]]:
    commands: list[list[str]] = []
    blocks = re.findall(r"^```(?:bash|sh|shell|console)\s*\n(.*?)^```", section, re.MULTILINE | re.DOTALL)
    for block in blocks:
        for line in block.replace("\\\n", " ").splitlines():
            lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|")
            lexer.whitespace_split = True
            lexer.commenters = "#"
            current: list[str] = []
            for token in [*lexer, ";"]:
                if token in {";", "&&", "||", "|", "&"}:
                    while current and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", current[0]):
                        current.pop(0)
                    if current:
                        commands.append(current)
                    current = []
                else:
                    current.append(token)
    return commands


def _parse(parser: argparse.ArgumentParser, args: list[str]) -> None:
    explicit = set(parser._option_string_actions)
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                if args and sub is action.choices.get(args[0]):
                    explicit.update(sub._option_string_actions)
    for arg in args:
        if arg == "--":
            break
        if arg.startswith("--"):
            option = arg.split("=", 1)[0]
            assert option in explicit, f"Documented option {option} is not explicitly defined for {args}"
    parser.parse_args(args)


def _check_install_target(target: str, project: dict) -> None:
    extras = project.get("optional-dependencies", {})
    match = re.fullmatch(r"\.(?:\[([a-zA-Z0-9_,-]+)\])?", target)
    assert match, f"Unexpected install target: {target}"
    if match.group(1):
        for extra in match.group(1).split(","):
            assert extra in extras, f"Unknown optional extra: {extra}"


def _check_command(tokens: list[str]) -> None:
    config = _pyproject()
    project = config["project"]
    scripts: dict[str, str] = project.get("scripts", {})
    extras = project.get("optional-dependencies", {})

    if tokens[:2] == ["uv", "run"]:
        tokens = tokens[2:]
        assert tokens, "uv run has no command"

    cmd, args = tokens[0], tokens[1:]
    if cmd in scripts:
        module, _, attr = scripts[cmd].partition(":")
        assert callable(getattr(importlib.import_module(module), attr, None)), scripts[cmd]
        if scripts[cmd] == "src.cli.app:main":
            _parse(build_rag_parser(), args)
        elif scripts[cmd] == "src.cli.main:main":
            _parse(build_parser(), args)
        else:
            pytest.fail(f"Add argument checks for documented entry point {cmd}")
        return

    if tokens[:2] == ["uv", "sync"]:
        rest = iter(tokens[2:])
        for arg in rest:
            if arg == "--extra":
                extra = next(rest, "")
                assert extra in extras, f"Unknown optional extra: {extra}"
            elif arg == "--python":
                assert next(rest, ""), "uv sync --python needs a version"
            else:
                pytest.fail(f"Unchecked uv sync argument: {arg}")
        return

    if cmd == "source":
        assert args == [".venv/bin/activate"], tokens
        return

    if cmd in {"python", "python3"}:
        assert len(args) >= 2 and args[0] == "-m", f"Unchecked Python command: {tokens}"
        module = args[1]
        if module == "venv":
            assert args[2:] == [".venv"], tokens
        elif module == "pip":
            assert args[2:] == ["install", "-e", args[-1]], tokens
            _check_install_target(args[-1], project)
        else:
            pytest.fail(f"Unknown Python module command: {tokens}")
        return

    if cmd == "pip":
        assert args == ["install", "-e", args[-1]], tokens
        _check_install_target(args[-1], project)
        return

    pytest.fail(f"README Quick Start uses an unknown command: {shlex.join(tokens)}")


def test_readme_quick_start_commands_exist() -> None:
    commands = _commands(_quick_start())
    assert commands, "No commands found in README Quick Start"
    for tokens in commands:
        _check_command(tokens)


def test_readme_quick_start_rejects_missing_commands_and_options() -> None:
    for tokens in (
        ["rag-brain", "index"],
        ["rag", "nonexistent"],
    ):
        with pytest.raises((AssertionError, SystemExit, pytest.fail.Exception)):
            _check_command(tokens)
    with pytest.raises(AssertionError):
        _check_command(["rag", "stats", "--kb", "sample_corpus"])


def test_registered_cli_entry_points_are_installed_and_run() -> None:
    scripts: dict[str, str] = _pyproject()["project"]["scripts"]
    for name in scripts:
        executable = Path(sys.executable).parent / name
        assert executable.is_file(), f"{name} is not installed; run pip install -e '.[dev]'"
        result = subprocess.run(
            [str(executable), "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "usage:" in result.stdout.lower()


def test_python_version_requirements_are_consistent() -> None:
    config = _pyproject()
    match = re.search(r"Python (\d+)\.(\d+)\+", _quick_start())
    assert match, "Quick Start must document the minimum Python version"
    version = f"{match.group(1)}.{match.group(2)}"
    assert config["project"]["requires-python"] == f">={version}"
    assert config["tool"]["ruff"]["target-version"] == f"py{match.group(1)}{match.group(2)}"
    assert config["tool"]["mypy"]["python_version"] == version

    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert re.findall(r'python-version:\s*"([^"]+)"', workflow) == [version]
