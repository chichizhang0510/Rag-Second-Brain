"""Convert local filesystem paths in ingestion diagnostics to knowledge-base-relative paths."""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path, PurePosixPath

_ABS = r"(?:file://[^\s'\x22<>]+|/(?!/)[^\s'\x22<>]+|[A-Za-z]:[\\/][^\s'\x22<>]*|\\\\[^\s'\x22<>]+)"

_QUOTED_ABS = re.compile(
    r"""(?P<q>['"])(?P<path>(?:file://|/|[A-Za-z]:[\\/]|\\\\)(?:\\.|(?!(?P=q)).)*?)(?P=q)"""
)
_BARE_ABS = re.compile(r"(?<![\w:/\\.<>-])" + _ABS)


def _replace_match(value: str, _match: re.Match[str]) -> str:
    return value


def _variants(path: Path) -> set[str]:
    values = {str(path), path.as_posix(), str(path.absolute())}
    try:
        resolved = path.resolve()
        values.update({str(resolved), resolved.as_posix()})
    except (OSError, RuntimeError):
        pass
    for value in list(values):
        if value.startswith("/private/"):
            values.add(value[len("/private"):])
        elif value.startswith(("/var/", "/tmp/")):
            values.add("/private" + value)
    for value in list(values):
        values.add(repr(value)[1:-1])
    return {v for v in values if v and v not in {"/", ".", "\\"} and Path(v).is_absolute()}


def sanitize_ingest_message(message: str, kb_dir: Path | None, path: Path | None = None) -> str:
    """Return a diagnostic containing only relative paths or external file basenames."""
    replacements: dict[str, str] = {}
    if kb_dir is not None:
        root = kb_dir
        if path is not None:
            try:
                rel = path.relative_to(kb_dir).as_posix()
            except ValueError:
                try:
                    rel = path.resolve().relative_to(kb_dir.resolve()).as_posix()
                except (ValueError, OSError, RuntimeError):
                    rel = path.name
            for variant in _variants(path):
                replacements[variant] = rel
            try:
                resolved = path.resolve()
            except (OSError, RuntimeError):
                resolved = path
            if resolved.is_absolute():
                try:
                    target = resolved.relative_to(kb_dir.resolve()).as_posix()
                except (ValueError, OSError, RuntimeError):
                    target = resolved.name
                replacements.setdefault(str(resolved), target)
        for variant in _variants(root):
            replacements.setdefault(variant + "/", "")
        for variant in _variants(root):
            replacements.setdefault(variant, ".")

    for source in sorted(replacements, key=len, reverse=True):
        # Avoid replacing a sibling directory that merely shares the same prefix.
        boundary = "" if source.endswith(("/", "\\")) else r"(?=$|\.(?:\s|$)|[\s'\":,;)\]}>])"
        pattern = r"(?<![\w/\\])" + re.escape(source) + boundary
        message = re.sub(pattern, partial(_replace_match, replacements[source]), message)

    def external(value: str) -> str:
        normalized = value.replace("\\\\", "\\").replace("\\", "/").rstrip("/")
        return PurePosixPath(normalized).name or "<external path>"

    message = _QUOTED_ABS.sub(lambda m: m.group("q") + external(m.group("path")) + m.group("q"), message)

    def bare(m: re.Match[str]) -> str:
        value = m.group(0)
        trailing = ""
        while value and value[-1] in ".,;)]}>":
            trailing = value[-1] + trailing
            value = value[:-1]
        return external(value) + trailing

    return _BARE_ABS.sub(bare, message)
