"""Comprehensive tests for src.query (QueryPlanner, rule backend, Ollama backend, constraints, language)."""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx
import pytest

from src.contracts import QueryPlan
from src.query import (
    ConversationTurn,
    OllamaQueryPlannerBackend,
    QueryInputError,
    QueryPlanner,
    QueryPlannerConfig,
    detect_language,
    extract_constraints,
    is_followup_question,
    normalize_history,
)
from src.retrieve.followup import is_followup_question as legacy_is_followup
from src.retrieve.followup import resolve_followup_query

# ---------------------------------------------------------------------------
# Language detection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("How does Floyd-Warshall detect a negative cycle?", "en"),
        ("Compare B+ trees and LSM-Trees, and explain MVCC.", "en"),
        ("What is the price of a 14-day JR Pass?", "en"),
        ("12345?", "en"),
        ("模逆元在什么条件下存在？", "zh"),
        ("它的时间复杂度呢", "zh"),
        ("那另一个呢", "zh"),
        ("红黑树删除节点后的修复步骤是什么？", "zh"),
        ("主定理中的 a 代表什么？", "zh"),
        ("Java HashMap 的默认装载因子是多少？", "mixed"),
        ("Karatsuba 算法的时间复杂度是多少？", "mixed"),
        ("MVCC 是什么？", "mixed"),
        ("Raft 的日志复制是怎么进行的？", "mixed"),
        ("Mesh 节点指示灯是黄色说明什么？", "mixed"),
        ("介绍一下红黑树、AVL 树和 B+ 树", "mixed"),
    ],
)
def test_detect_language(text: str, expected: str) -> None:
    assert detect_language(text) == expected


# ---------------------------------------------------------------------------
# Constraint extraction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query,expected_substrings",
    [
        ("What is the price of a 14-day JR Pass?", ["14-day", "JR Pass"]),
        ("7天 JR Pass 多少钱？", ["7天", "JR Pass"]),
        ("What range of integers can 8-bit two's complement represent?", ["8-bit", "two's complement"]),
        ("What is the default load factor of Java HashMap?", ["Java HashMap"]),
        ("Is the time complexity O(n log n) or O(min(n, m))?", ["O(n log n)", "O(min(n, m))"]),
        ("Karatsuba 算法的时间复杂度是 O(n^1.585) 吗？", ["O(n^1.585)", "Karatsuba"]),
        ("Why can one lost packet stall every HTTP/2 stream?", ["HTTP/2"]),
        ("How does OAuth 2.0 PKCE work?", ["OAuth 2.0 PKCE"]),
        ("If Pi-hole is down, is the fallback resolver 1.1.1.1?", ["1.1.1.1", "Pi-hole"]),
        ("Mesh 节点指示灯是黄色说明什么？", ["黄色"]),
        ("哈希表的装载因子 0.75 和红黑树有什么区别？", ["0.75", "装载因子", "红黑树"]),
    ],
)
def test_extract_constraints(query: str, expected_substrings: list[str]) -> None:
    got = extract_constraints(query)
    got_lower = [c.lower() for c in got]
    for exp in expected_substrings:
        assert any(exp.lower() in item for item in got_lower), f"Expected {exp!r} in {got!r}"


# ---------------------------------------------------------------------------
# Input validation (1000-character limit) & fast-path skipping (~0 ms)
# ---------------------------------------------------------------------------


def test_input_length_limit_and_empty_validation() -> None:
    planner = QueryPlanner(QueryPlannerConfig(backend="rule"))

    with pytest.raises(QueryInputError):
        planner.plan("")

    with pytest.raises(QueryInputError):
        planner.plan("   \n\t  ")

    ok_1000 = "a" * 1000
    plan = planner.plan(ok_1000)
    assert plan.original_query == ok_1000
    assert plan.sub_queries == (ok_1000,)

    with pytest.raises(QueryInputError):
        planner.plan("a" * 1001)


class _SpyLLMBackend:
    def __init__(self) -> None:
        self.calls: int = 0

    def plan(
        self,
        query: str,
        history: tuple[ConversationTurn, ...],
        *,
        detected_lang: Any,
        is_followup: bool,
        constraints: tuple[str, ...],
    ) -> QueryPlan | None:
        self.calls += 1
        return None


@pytest.mark.parametrize(
    "standalone_query",
    [
        "How does Floyd-Warshall detect a negative cycle?",
        "When does a modular inverse exist?",
        "What range of integers can 8-bit two's complement represent?",
        "When is it better to use a balanced BST than a hash table?",
        "What are the pros and cons of spinlocks?",
        "How do read and write locks work?",
        "模逆元在什么条件下存在？",
        "红黑树删除节点后的修复步骤是什么？",
        "Java HashMap 的默认装载因子是多少？",
    ],
)
def test_standalone_single_questions_skip_rewriting_fast(standalone_query: str) -> None:
    spy = _SpyLLMBackend()
    planner = QueryPlanner(QueryPlannerConfig(backend="auto"), llm_backend=spy)

    t0 = time.perf_counter()
    plan = planner.plan(standalone_query)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert spy.calls == 0
    assert plan.original_query == standalone_query
    assert plan.resolved_query == standalone_query
    assert plan.sub_queries == (standalone_query,)
    assert plan.is_followup is False
    assert elapsed_ms < 25.0


# ---------------------------------------------------------------------------
# Follow-up & coreference resolution (R3 F5 cases + EN/ZH/mixed)
# ---------------------------------------------------------------------------


def test_r3_f5_and_the_other_one_uses_sibling_headings() -> None:
    planner = QueryPlanner(QueryPlannerConfig(backend="rule"))
    history = [
        ConversationTurn(
            question="How does Kruskal's algorithm build an MST?",
            answer="Kruskal's algorithm sorts edges by weight and adds them using Union-Find. [1]",
            heading_path="Algorithms.md > Minimum Spanning Tree > Kruskal's Algorithm",
            sibling_headings=("Kruskal's Algorithm", "Prim's Algorithm"),
        )
    ]

    plan = planner.plan("And the other one?", history)
    assert plan.is_followup is True
    assert "Prim" in plan.resolved_query
    assert "Kruskal" not in plan.resolved_query
    assert "(context:" not in plan.resolved_query
    assert "(regarding:" not in plan.resolved_query
    assert len(plan.sub_queries) == 1


def test_r3_f5_zh_other_one_uses_sibling_headings() -> None:
    planner = QueryPlanner(QueryPlannerConfig(backend="rule"))
    history = [
        ConversationTurn(
            question="Kruskal 算法如何构造最小生成树？",
            answer="Kruskal 按边权排序并用并查集避免成环。",
            heading_path="Algorithms.md > 最小生成树 > Kruskal 算法",
            sibling_headings=("Kruskal 算法", "Prim 算法"),
        )
    ]

    plan = planner.plan("那另一个呢", history)
    assert plan.is_followup is True
    assert "Prim" in plan.resolved_query
    assert "Kruskal" not in plan.resolved_query
    assert plan.detected_lang == "zh"


def test_r3_f5_tell_me_more_expands_without_verbatim_concat() -> None:
    planner = QueryPlanner(QueryPlannerConfig(backend="rule"))
    history = [
        ConversationTurn(
            question="When is a spinlock preferable to a mutex?",
            answer="A spinlock is preferable when hold times are very short on multi-core CPUs. [1]",
            heading_path="OS.md > Concurrency > Spinlock vs Mutex",
        )
    ]

    plan = planner.plan("Tell me more", history)
    assert plan.is_followup is True
    assert "spinlock" in plan.resolved_query.lower()
    assert "mutex" in plan.resolved_query.lower()
    assert "very short on multi-core CPUs" not in plan.resolved_query
    assert "(context:" not in plan.resolved_query


def test_r3_f5_why_followup_resolves_causally() -> None:
    planner = QueryPlanner(QueryPlannerConfig(backend="rule"))
    history = [
        ConversationTurn(
            question="How does consistent hashing assign a key to a node?",
            answer="Each key is hashed onto a ring and assigned to the first node clockwise. [1]",
            heading_path="Distributed.md > Consistent Hashing",
        )
    ]

    plan = planner.plan("Why?", history)
    assert plan.is_followup is True
    assert "consistent hashing" in plan.resolved_query.lower()
    assert plan.resolved_query.lower().startswith("why")
    assert "(context:" not in plan.resolved_query


def test_r3_f5_zh_virtual_nodes_pronoun_resolution() -> None:
    planner = QueryPlanner(QueryPlannerConfig(backend="rule"))
    history = [
        ConversationTurn(
            question="一致性哈希中虚拟节点有什么作用？",
            answer="虚拟节点将一个物理节点映射到环上多个位置以平滑数据分布。[1]",
            heading_path="Distributed.md > 一致性哈希 > 虚拟节点",
        )
    ]

    plan = planner.plan("它和负载均衡有什么关系？", history)
    assert plan.is_followup is True
    assert "虚拟节点" in plan.resolved_query
    assert "负载均衡" in plan.resolved_query
    assert "它" not in plan.resolved_query
    assert plan.detected_lang == "zh"


def test_zh_its_time_complexity_followup() -> None:
    planner = QueryPlanner(QueryPlannerConfig(backend="rule"))
    history = [
        ConversationTurn(
            question="快速排序怎么实现？",
            answer="选择一个基准元素进行分区并递归排序左右两部分。",
            heading_path="Sorting.md > 快速排序",
        )
    ]

    plan = planner.plan("它的时间复杂度呢", history)
    assert plan.is_followup is True
    assert "快速排序" in plan.resolved_query
    assert "时间复杂度" in plan.resolved_query
    assert "它" not in plan.resolved_query


def test_former_and_latter_resolution_en_and_zh() -> None:
    planner = QueryPlanner(QueryPlannerConfig(backend="rule"))
    en_hist = [("What is the difference between a mutex and a spinlock?", "Mutex sleeps; spinlock busy-waits.")]
    p_former = planner.plan("When should I use the former?", en_hist)
    p_latter = planner.plan("What is the downside of the latter?", en_hist)
    assert "mutex" in p_former.resolved_query.lower()
    assert "spinlock" in p_latter.resolved_query.lower()

    zh_hist = [("红黑树和 AVL 树有什么区别？", "AVL 树更严格平衡，红黑树旋转更少。")]
    zh_former = planner.plan("前者的插入复杂度是多少？", zh_hist)
    zh_latter = planner.plan("后者适合什么场景？", zh_hist)
    assert "红黑树" in zh_former.resolved_query
    assert "AVL" in zh_latter.resolved_query


def test_chained_multiturn_followup_walks_back_to_substantive_turn() -> None:
    planner = QueryPlanner(QueryPlannerConfig(backend="rule"))
    history = [
        ConversationTurn(
            question="How does Kruskal's algorithm build an MST?",
            answer="Sorts edges and uses Union-Find.",
            heading_path="Algo.md > MST > Kruskal's Algorithm",
            sibling_headings=("Kruskal's Algorithm", "Prim's Algorithm"),
        ),
        ConversationTurn(
            question="Why?",
            answer="Sorting ensures greedy selection of minimum weight non-cycle edges.",
            heading_path="Algo.md > MST > Kruskal's Algorithm",
            sibling_headings=("Kruskal's Algorithm", "Prim's Algorithm"),
        ),
    ]
    plan = planner.plan("And the other one?", history)
    assert plan.is_followup is True
    assert "Prim" in plan.resolved_query


# ---------------------------------------------------------------------------
# Multi-part decomposition (R3 F6 cases + EN/ZH/mixed)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query,min_subs,max_subs,expected_tokens",
    [
        (
            "Compare B+ trees and LSM-Trees, and explain MVCC.",
            2,
            4,
            ["B+ trees", "LSM-Trees", "MVCC"],
        ),
        (
            "What are the trade-offs between JWT and session cookies, and how does PKCE work?",
            2,
            4,
            ["JWT", "session cookies", "PKCE"],
        ),
        (
            "Compare Raft vs Paxos",
            2,
            3,
            ["Raft", "Paxos"],
        ),
        (
            "Explain Raft, Paxos, and Zab",
            3,
            3,
            ["Raft", "Paxos", "Zab"],
        ),
        (
            "介绍一下红黑树、AVL 树和 B+ 树",
            3,
            3,
            ["红黑树", "AVL", "B+"],
        ),
        (
            "What is the time complexity of quicksort and mergesort?",
            2,
            2,
            ["quicksort", "mergesort"],
        ),
        (
            "BFS 和 DFS 分别使用什么数据结构？",
            2,
            2,
            ["BFS", "DFS"],
        ),
        (
            "红黑树和 AVL 树的区别是什么？",
            2,
            3,
            ["红黑树", "AVL"],
        ),
        (
            "What is Raft? How does log replication work?",
            2,
            2,
            ["Raft", "log replication"],
        ),
        (
            "Explain Raft, Paxos, Zab, Viewstamped Replication, and Multi-Paxos",
            2,
            4,
            ["Raft", "Paxos", "Zab"],
        ),
    ],
)
def test_multipart_decomposition(
    query: str,
    min_subs: int,
    max_subs: int,
    expected_tokens: list[str],
) -> None:
    planner = QueryPlanner(QueryPlannerConfig(backend="rule"))
    plan = planner.plan(query)
    assert min_subs <= len(plan.sub_queries) <= max_subs, f"Got sub_queries={plan.sub_queries!r}"
    joined = " ".join(plan.sub_queries).lower()
    for tok in expected_tokens:
        assert tok.lower() in joined, f"Missing {tok!r} in {plan.sub_queries!r}"


# ---------------------------------------------------------------------------
# Ollama JSON-mode backend (mocked HTTP transport — no Ollama server needed)
# ---------------------------------------------------------------------------


def _make_mock_client(
    tags_models: list[str],
    chat_handler: Any,
    *,
    tags_status: int = 200,
) -> httpx.Client:
    def transport_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            if tags_status != 200:
                return httpx.Response(tags_status, json={"error": "tags error"})
            return httpx.Response(200, json={"models": [{"name": m} for m in tags_models]})
        if request.url.path == "/api/chat":
            return chat_handler(request)
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(transport_handler))


def test_ollama_backend_prefers_qwen3_4b_and_validates_schema() -> None:
    captured_bodies: list[dict[str, Any]] = []

    def chat_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_bodies.append(body)
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "resolved_query": "How does Prim's Algorithm build an MST?",
                            "sub_queries": ["How does Prim's Algorithm build an MST?"],
                            "is_followup": True,
                            "constraints": ["Prim's Algorithm", "MST"],
                        }
                    ),
                }
            },
        )

    client = _make_mock_client(["qwen2.5:3b", "qwen3:4b"], chat_handler)
    cfg = QueryPlannerConfig(backend="auto")
    backend = OllamaQueryPlannerBackend(cfg, http_client=client)
    planner = QueryPlanner(cfg, llm_backend=backend)

    history = [
        ConversationTurn(
            question="How does Kruskal's algorithm build an MST?",
            answer="Sorts edges and uses Union-Find.",
            heading_path="Algo.md > MST > Kruskal's Algorithm",
            sibling_headings=("Kruskal's Algorithm", "Prim's Algorithm"),
        )
    ]

    plan = planner.plan("And the other one?", history)
    assert len(captured_bodies) == 1
    assert captured_bodies[0]["model"] == "qwen3:4b"
    assert isinstance(captured_bodies[0]["format"], dict)
    assert plan.resolved_query == "How does Prim's Algorithm build an MST?"
    assert plan.sub_queries == ("How does Prim's Algorithm build an MST?",)
    assert plan.is_followup is True
    assert "Prim's Algorithm" in plan.constraints


def test_ollama_backend_falls_back_to_qwen25_3b_when_qwen3_absent() -> None:
    used_models: list[str] = []

    def chat_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        used_models.append(body["model"])
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "resolved_query": "Compare B+ trees and LSM-Trees, and explain MVCC.",
                            "sub_queries": [
                                "Compare B+ trees and LSM-Trees",
                                "Explain MVCC",
                            ],
                            "is_followup": False,
                            "constraints": ["MVCC"],
                        }
                    )
                }
            },
        )

    client = _make_mock_client(["qwen2.5:3b", "llama3:8b"], chat_handler)
    cfg = QueryPlannerConfig(backend="auto")
    backend = OllamaQueryPlannerBackend(cfg, http_client=client)
    planner = QueryPlanner(cfg, llm_backend=backend)

    plan = planner.plan("Compare B+ trees and LSM-Trees, and explain MVCC.")
    assert used_models == ["qwen2.5:3b"]
    assert plan.sub_queries == ("Compare B+ trees and LSM-Trees", "Explain MVCC")
    # Deterministic rule constraints (B+ trees, LSM-Trees, MVCC) are preserved
    joined_c = " ".join(plan.constraints).lower()
    assert "mvcc" in joined_c
    assert "lsm-trees" in joined_c


@pytest.mark.parametrize(
    "bad_response",
    [
        httpx.Response(500, json={"error": "boom"}),
        httpx.Response(200, json={"message": {"content": "not json at all"}}),
        httpx.Response(200, json={"message": {"content": json.dumps({"resolved_query": "", "sub_queries": ["a"], "is_followup": False, "constraints": []})}}),
        httpx.Response(200, json={"message": {"content": json.dumps({"resolved_query": "ok", "sub_queries": [], "is_followup": False, "constraints": []})}}),
        httpx.Response(200, json={"message": {"content": json.dumps({"resolved_query": "ok", "sub_queries": ["a"], "is_followup": "yes", "constraints": []})}}),
        httpx.Response(200, json={"message": {"content": json.dumps({"resolved_query": "ok", "sub_queries": ["a"], "is_followup": False, "constraints": [123]})}}),
    ],
)
def test_ollama_backend_invalid_responses_fall_back_to_rules(bad_response: httpx.Response) -> None:
    client = _make_mock_client(["qwen2.5:3b"], lambda _req: bad_response)
    cfg = QueryPlannerConfig(backend="auto")
    backend = OllamaQueryPlannerBackend(cfg, http_client=client)
    planner = QueryPlanner(cfg, llm_backend=backend)

    plan = planner.plan("Compare B+ trees and LSM-Trees, and explain MVCC.")
    assert len(plan.sub_queries) == 2
    assert "MVCC" in plan.sub_queries[1]


def test_ollama_timeout_falls_back_cleanly_to_rule_backend() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    client = _make_mock_client(["qwen2.5:3b"], timeout_handler)
    cfg = QueryPlannerConfig(backend="auto", timeout_sec=0.1)
    backend = OllamaQueryPlannerBackend(cfg, http_client=client)
    planner = QueryPlanner(cfg, llm_backend=backend)

    plan = planner.plan("Compare Raft vs Paxos")
    assert len(plan.sub_queries) >= 2
    assert any("Raft" in sq for sq in plan.sub_queries)
    assert any("Paxos" in sq for sq in plan.sub_queries)


def test_ollama_unavailable_models_falls_back_to_rule_backend() -> None:
    client = _make_mock_client(["nomic-embed-text"], lambda _req: httpx.Response(500))
    cfg = QueryPlannerConfig(backend="auto")
    backend = OllamaQueryPlannerBackend(cfg, http_client=client)
    assert backend.resolve_model() is None

    planner = QueryPlanner(cfg, llm_backend=backend)
    plan = planner.plan("Explain Raft, Paxos, and Zab")
    assert len(plan.sub_queries) == 3


# ---------------------------------------------------------------------------
# Config, history normalization & legacy followup.py delegation
# ---------------------------------------------------------------------------


def test_config_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_QUERY_PLANNER_BACKEND", "rule")
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    monkeypatch.setenv("RAG_QUERY_OLLAMA_MODEL", "qwen3:4b")
    monkeypatch.setenv("RAG_QUERY_TIMEOUT_SEC", "2.5")
    monkeypatch.setenv("RAG_QUERY_MAX_CHARS", "800")

    cfg = QueryPlannerConfig.from_env()
    assert cfg.backend == "rule"
    assert cfg.ollama_host == "http://127.0.0.1:11434"
    assert cfg.ollama_model == "qwen3:4b"
    assert cfg.timeout_sec == 2.5
    assert cfg.max_query_chars == 800


def test_normalize_history_accepts_tuples_dicts_and_turns() -> None:
    turns = normalize_history(
        [
            ("Q1?", "A1"),
            {
                "query": "Q2?",
                "answer": "A2",
                "heading_path": "Doc.md > Sec",
                "sibling_headings": ["Sec", "Other"],
                "cited_paths": ["Doc.md"],
            },
            ConversationTurn(question="Q3?", answer="A3"),
        ]
    )
    assert len(turns) == 3
    assert turns[0].question == "Q1?"
    assert turns[1].sibling_headings == ("Sec", "Other")
    assert turns[2].question == "Q3?"


def test_legacy_followup_delegates_to_query_package() -> None:
    assert legacy_is_followup("Tell me more") is is_followup_question("Tell me more")
    hist = [("MVCC 是什么？", "MVCC 保留多版本数据。[1]")]
    resolved = resolve_followup_query("它和快照隔离有什么关系？", hist)
    assert "MVCC" in resolved and "快照隔离" in resolved
    assert resolve_followup_query("", hist) == ""
    assert resolve_followup_query("How does Raft work?", []) == "How does Raft work?"


# ---------------------------------------------------------------------------
# Optional live Ollama integration test (skipped unless RAG_RUN_OLLAMA_INTEGRATION=1)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.environ.get("RAG_RUN_OLLAMA_INTEGRATION") != "1",
    reason="Optional Ollama integration test; set RAG_RUN_OLLAMA_INTEGRATION=1 to run.",
)
def test_ollama_live_integration() -> None:
    cfg = QueryPlannerConfig(backend="ollama", timeout_sec=30.0)
    backend = OllamaQueryPlannerBackend(cfg)
    model = backend.resolve_model()
    if model is None:
        pytest.skip("No preferred Ollama model (qwen3:4b / qwen2.5:3b) available locally.")

    planner = QueryPlanner(cfg, llm_backend=backend)
    history = [
        ConversationTurn(
            question="How does Kruskal's algorithm build an MST?",
            answer="Kruskal's algorithm sorts all edges and adds them using Union-Find.",
            heading_path="Algorithms.md > MST > Kruskal's Algorithm",
            sibling_headings=("Kruskal's Algorithm", "Prim's Algorithm"),
        )
    ]
    plan = planner.plan("And the other one?", history)
    assert isinstance(plan, QueryPlan)
    assert plan.is_followup is True
    assert "prim" in plan.resolved_query.lower()
    assert 1 <= len(plan.sub_queries) <= 4
