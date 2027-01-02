from dataclasses import dataclass
from typing import Literal, Protocol, Sequence

# Track A 输出 → Track B 消费
@dataclass(frozen=True, slots=True)
class ChunkRecord:
    chunk_id: str                  # "{doc_sha8}:{parent_idx}:{child_idx}"
    parent_id: str                 # 指向父块（章节级，<=1100 tokens）
    rel_path: str
    file_type: Literal["md", "txt", "pdf"]
    heading_path: str              # "DiscreteMath.md > Number Theory > Modular Inverse"
    contextual_header: str         # 注入检索文本前部的上下文头
    text: str                      # 干净子块文本（绝不在词/公式/代码块中间切断）
    parent_text: str               # 父块全文（供生成阶段使用）
    sibling_headings: tuple[str, ...]  # 同级章节标题（供 "And the other one?" 追问使用）
    content_kind: Literal["prose", "table", "code", "math", "mixed"]
    page_number: int | None
    start_line: int
    end_line: int
    tags: tuple[str, ...]

# Track B 输出 → Track D/E 消费
class HybridIndexStore(Protocol):
    index_version: str
    def sync(self, kb_dir: str) -> dict[str, int]: ...
    def search_hybrid(
        self,
        query: str,
        *,
        top_k: int = 20,
        filters: dict[str, object] | None = None,
        mode: Literal["hybrid", "dense", "bm25"] = "hybrid",
    ) -> list["RetrievedCandidate"]: ...
    def get_parent(self, parent_id: str) -> ChunkRecord | None: ...

# Track D 输出 → 编排器 & Track E 消费
@dataclass(frozen=True, slots=True)
class QueryPlan:
    original_query: str
    resolved_query: str            # 指代消解后的独立查询
    sub_queries: tuple[str, ...]   # 1..4 个子查询（单问长度为 1）
    is_followup: bool
    detected_lang: Literal["en", "zh", "mixed"]
    constraints: tuple[str, ...]   # 关键限定词（如 "14-day", "O(min(n,m))", "Java HashMap"）

# Track E 输出 → API / CLI / Eval 消费
@dataclass(frozen=True, slots=True)
class GroundedAnswer:
    answer: str
    abstained: bool
    evidence_level: Literal["high", "medium", "abstain"]
    mode_used: Literal["ollama", "extractive"]
    citations: tuple[dict[str, object], ...]     # 连续编号 [1..N]，含 rel_path, heading_path, snippet, score
    sentence_attribution: tuple[float, ...]      # 每句对所引父块的归因蕴含分 [0, 1]
    sub_query_coverage: dict[str, bool]          # 每个子问题是否已被证据覆盖
    latency_ms: dict[str, float]                 # query_plan / retrieve / rerank / generate / verify

# Track F 严格评测样本契约
@dataclass(frozen=True, slots=True)
class StrictEvalCase:
    case_id: str
    corpus: Literal["sample_corpus", "knowledge_base", "custom_pdf"]
    turns: tuple[str, ...]                       # 单轮 length=1，多轮追问 length>=2
    must_abstain: bool
    required_facts: tuple[str, ...]              # 必须全部语义覆盖的原子事实（非任一关键词）
    forbidden_claims: tuple[str, ...]            # 不得出现的错误断言（如用 7天 冒充 14天）
    expected_sources: tuple[str, ...]            # 至少命中其一的正确源文件/章节
