"""Bilingual EN + CJK (unigram + bigram) tokenizer for BM25."""

from __future__ import annotations

import re

EN_RE = re.compile(r"[a-z0-9]+")
CJK_RUN_RE = re.compile(r"[一-鿿]+")


def tokenize(text: str) -> list[str]:
    """Tokenize mixed English and CJK text for BM25.

    - English/alphanumeric words are lowercased.
    - CJK runs emit both unigrams and contiguous bigrams so Chinese
      multi-character terms (e.g. '拓扑排序', '记忆化') match precisely
      without requiring external segmentation dictionaries.
    """
    lower = text.lower()
    tokens = EN_RE.findall(lower)
    for run in CJK_RUN_RE.findall(lower):
        tokens.extend(run)
        if len(run) >= 2:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens
