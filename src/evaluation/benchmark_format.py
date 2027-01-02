"""Canonical formatting for retrieval benchmark tables (shared by API/UI and README)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any


def format_decimal(value: float | int | str, decimals: int = 3) -> str:
    """Format a numeric metric with deterministic ROUND_HALF_UP rounding."""
    quant = Decimal("1") if decimals <= 0 else Decimal("1." + "0" * decimals)
    d = Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP)
    return f"{d:.{decimals}f}"


def format_benchmark_row(row: dict[str, Any]) -> dict[str, str]:
    """Return canonical display strings for a single benchmark_results.json row."""
    xling = row.get("cross_lingual_accuracy")
    return {
        "config": str(row.get("config", "")),
        "recall_at_1": format_decimal(row["recall_at_1"], 3),
        "recall_at_3": format_decimal(row["recall_at_3"], 3),
        "recall_at_5": format_decimal(row["recall_at_5"], 3),
        "mrr": format_decimal(row["mrr"], 3),
        "ndcg_at_5": format_decimal(row["ndcg_at_5"], 3),
        "abstention_accuracy": format_decimal(row["abstention_accuracy"], 3),
        "cross_lingual_accuracy": format_decimal(xling, 3) if xling is not None else "--",
        "latency_p50_ms": f"{format_decimal(row['latency_p50_ms'], 1)} ms",
        "latency_p95_ms": f"{format_decimal(row['latency_p95_ms'], 1)} ms",
    }


def enrich_benchmark_results(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach a canonical 'formatted' dict to each benchmark row."""
    enriched: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["formatted"] = format_benchmark_row(row)
        enriched.append(item)
    return enriched


def render_benchmark_markdown_table(rows: list[dict[str, Any]]) -> str:
    """Render the README Markdown table directly from benchmark_results.json rows."""
    lines = [
        "| Config | R@1 | R@3 | R@5 | MRR | nDCG@5 | Abstention | Cross-Lingual | p50 Latency |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        f = format_benchmark_row(row)
        lines.append(
            f"| `{f['config']}` | {f['recall_at_1']} | {f['recall_at_3']} | {f['recall_at_5']} | "
            f"{f['mrr']} | {f['ndcg_at_5']} | {f['abstention_accuracy']} | "
            f"{f['cross_lingual_accuracy']} | {f['latency_p50_ms']} |"
        )
    return "\n".join(lines)
