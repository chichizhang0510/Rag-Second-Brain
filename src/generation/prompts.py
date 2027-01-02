"""Strict citation-grounded prompt construction for local Ollama generation."""

from __future__ import annotations

from src.contracts import QueryPlan
from src.generation.crag import CRAGDecision


def build_grounded_messages(
    plan: QueryPlan,
    crag_decision: CRAGDecision,
    *,
    max_passage_chars: int = 1800,
) -> list[dict[str, str]]:
    """Build strict system + user chat messages requiring [n] citations on every sentence."""
    lang = plan.detected_lang
    if lang == "zh":
        lang_rule = "请使用简体中文回答（与用户问题语言一致）。"
        abstain_line = "如果参考片段中没有足够依据，请直接回答：知识库中未找到足够依据回答该问题。"
    elif lang == "mixed":
        lang_rule = "Answer in the primary language of the user's question (matching Chinese/English terms naturally)."
        abstain_line = "If the evidence does not support the answer, abstain clearly."
    else:
        lang_rule = "Answer in English (matching the language of the user's question)."
        abstain_line = "If the evidence does not support the answer, state clearly that your notes do not contain enough evidence."

    system_rules = [
        "You are a strict citation-grounded personal knowledge assistant.",
        "Follow EVERY rule below without exception:",
        "1. Answer ONLY using facts explicitly stated in the numbered evidence passages [1..N].",
        "2. Use ZERO outside knowledge, assumptions, or extrapolations.",
        "3. Put inline citation markers like [1] or [1][2] at the end of EVERY factual sentence.",
        f"4. {lang_rule}",
        "5. Cover EVERY sub-query listed below. If a sub-query is not supported by the evidence, explicitly say the notes do not cover that part.",
        "6. If any constraint (number, duration, version, algorithm, or entity) in the question differs from the evidence (for example, question asks 14-day but notes only mention 7-day), explicitly state the mismatch or abstain; NEVER present the wrong fact as answering the asked constraint.",
        f"7. {abstain_line}",
        "8. Output ONLY the direct final answer in 2-4 concise sentences with inline [n] citations. NEVER include meta-reasoning, task narration, or preamble (e.g., never write 'We are given', 'The sub-query is', 'Based on the provided evidence', 'Let us analyze'). No <think> tags, no markdown headings, no raw LaTeX commands, no code fences.",
    ]

    if crag_decision.route == "ambiguous":
        if crag_decision.uncovered_sub_queries:
            uncovered_list = "; ".join(crag_decision.uncovered_sub_queries)
            system_rules.append(
                f"9. PARTIAL EVIDENCE MODE: Give a concise, hedged partial answer for the covered parts only, "
                f"and explicitly note that your notes do not cover: {uncovered_list}."
            )
        else:
            system_rules.append(
                "9. PARTIAL EVIDENCE MODE: Evidence confidence is moderate; keep your answer cautious and strictly limited to what is directly supported."
            )

    evidence_blocks: list[str] = []
    for idx, passage in enumerate(crag_decision.selected_passages, start=1):
        header = passage.heading_path or passage.rel_path or f"Source {idx}"
        body = passage.generation_text[:max_passage_chars].strip()
        evidence_blocks.append(f'[{idx}] {header} ({passage.rel_path})\n"""\n{body}\n"""')

    sub_queries = plan.sub_queries if plan.sub_queries else (plan.resolved_query,)
    sub_query_lines = "\n".join(f"- {sq}" for sq in sub_queries)

    constraint_block = ""
    if plan.constraints:
        constraint_block = f"\n## Constraints\n{', '.join(plan.constraints)}\n"

    user_content = (
        f"## Numbered Evidence\n"
        f"{chr(10).join(evidence_blocks)}\n\n"
        f"## Sub-Queries to Cover\n"
        f"{sub_query_lines}\n"
        f"{constraint_block}\n"
        f"## Question\n"
        f"{plan.resolved_query}"
    )

    return [
        {"role": "system", "content": "\n".join(system_rules)},
        {"role": "user", "content": user_content},
    ]
