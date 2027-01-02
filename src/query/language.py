"""Fast deterministic language detection for EN, ZH, and mixed queries."""

from __future__ import annotations

import re

from src.query.types import DetectedLang

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
# Meaningful Latin words/identifiers: 2+ letters, or technical symbols like C++, B+, C#
_LATIN_TECH_RE = re.compile(r"(?:[A-Za-z]{2,}|\b[A-Za-z][+#]+)")


def detect_language(text: str) -> DetectedLang:
    """Classify text as 'en', 'zh', or 'mixed'."""
    if not text:
        return "en"
    has_cjk = bool(_CJK_RE.search(text))
    if not has_cjk:
        return "en"
    has_latin = bool(_LATIN_TECH_RE.search(text))
    if has_latin:
        return "mixed"
    return "zh"
