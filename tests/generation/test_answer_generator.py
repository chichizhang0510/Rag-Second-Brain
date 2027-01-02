"""Comprehensive unit and optional real-Ollama integration tests for Track E AnswerGenerator."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import httpx
import pytest

from src.contracts import GroundedAnswer, QueryPlan
from src.generation import (
    AnswerGenerator,
    EvidencePassage,
    GenerationConfig,
)
from src.generation.text_utils import (
    extract_clean_sentences,
    is_mid_word_start,
    strip_leading_connector,
    strip_pdf_subheading_prefix,
)
from src.llm_client.exceptions import LLMClientError
from src.llm_client.ollama_provider import OllamaChatLLM, _StreamThinkFilter


class MockReranker:
    """Deterministic mock implementing Track B's RerankerProtocol.score(query, passages)."""

    def __init__(self, scorer: Callable[[str, str], float]) -> None:
        self._scorer = scorer
        self.calls: list[tuple[str, list[str]]] = []

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        plist = list(passages)
        self.calls.append((query, plist))
        return [max(0.0, min(1.0, float(self._scorer(query, p)))) for p in plist]


class MockOllamaClient:
    """Mock Ollama client supporting both generate() and generate_stream()."""

    def __init__(
        self,
        response: str = "",
        *,
        stream_chunks: list[str] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.response = response
        self.stream_chunks = stream_chunks
        self.error = error
        self.generate_calls: list[dict[str, Any]] = []
        self.stream_calls: list[dict[str, Any]] = []

    def generate(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_sec: float | None = None,
    ) -> str:
        self.generate_calls.append(
            {
                "messages": messages,
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "timeout_sec": timeout_sec,
            }
        )
        if self.error is not None:
            raise self.error
        return self.response

    def generate_stream(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_sec: float | None = None,
        on_token: Callable[[str], None] | None = None,
    ) -> Iterator[str]:
        self.stream_calls.append(
            {
                "messages": messages,
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "timeout_sec": timeout_sec,
            }
        )
        if self.error is not None:
            raise self.error
        chunks = self.stream_chunks if self.stream_chunks is not None else [self.response]
        for ch in chunks:
            if on_token is not None:
                on_token(ch)
            yield ch


def _plan(
    query: str,
    *,
    sub_queries: tuple[str, ...] | None = None,
    lang: str = "en",
    constraints: tuple[str, ...] = (),
    is_followup: bool = False,
) -> QueryPlan:
    return QueryPlan(
        original_query=query,
        resolved_query=query,
        sub_queries=sub_queries if sub_queries is not None else (query,),
        is_followup=is_followup,
        detected_lang=lang,  # type: ignore[arg-type]
        constraints=constraints,
    )


# ---------------------------------------------------------------------------
# 1. Ollama mode: defaults, qwen3 think suppression, streaming, fallback
# ---------------------------------------------------------------------------


def test_ollama_payload_defaults_and_qwen3_think_disabled() -> None:
    client_4b = OllamaChatLLM()
    assert client_4b.model == "qwen3:4b"
    assert client_4b.temperature == 0.1
    payload_4b = client_4b._build_payload(
        [{"role": "user", "content": "hi"}],
        model=None,
        temperature=None,
        max_tokens=256,
        stream=False,
    )
    assert payload_4b["model"] == "qwen3:4b"
    assert payload_4b["think"] is False
    assert payload_4b["options"] == {"temperature": 0.1, "num_predict": 256}

    # Configurable qwen2.5:3b (non-qwen3) and qwen3:8b
    client_25 = OllamaChatLLM(model="qwen2.5:3b")
    payload_25 = client_25._build_payload(
        [{"role": "user", "content": "hi"}],
        model=None,
        temperature=None,
        max_tokens=None,
        stream=True,
    )
    assert payload_25["model"] == "qwen2.5:3b"
    assert "think" not in payload_25

    client_8b = OllamaChatLLM(model="qwen3:8b")
    payload_8b = client_8b._build_payload(
        [{"role": "user", "content": "hi"}],
        model=None,
        temperature=None,
        max_tokens=None,
        stream=True,
    )
    assert payload_8b["model"] == "qwen3:8b"
    assert payload_8b["think"] is False


def test_stream_think_filter_strips_cross_chunk_think_tags() -> None:
    flt = _StreamThinkFilter()
    chunks = ["<thi", "nk>internal reasoning ", "step 1</thi", "nk>\nFinal answer [1]."]
    out = "".join(flt.feed(c) for c in chunks) + flt.flush()
    assert "<think>" not in out
    assert "internal reasoning" not in out
    assert out == "Final answer [1]."


def test_ollama_grounded_generation_and_streaming_callback() -> None:
    evidence = [
        EvidencePassage(
            chunk_id="raft-1",
            parent_id="raft-p1",
            rel_path="distributed.md",
            heading_path="distributed.md > Raft Log Replication",
            text="The leader sends AppendEntries RPCs to followers and commits an entry once stored on a majority.",
            parent_text="The leader sends AppendEntries RPCs to followers and commits an entry once stored on a majority.",
            score=0.92,
        )
    ]
    reranker = MockReranker(lambda q, p: 0.91 if "AppendEntries" in p else 0.1)
    mock_ollama = MockOllamaClient(
        stream_chunks=[
            "<think>checking</think>",
            "The leader replicates logs via AppendEntries RPCs ",
            "and commits entries after a majority stores them [1].",
        ]
    )
    gen = AnswerGenerator(
        config=GenerationConfig(mode="ollama", ollama_model="qwen3:4b", temperature=0.1),
        reranker=reranker,
        ollama_client=mock_ollama,
    )

    tokens: list[str] = []
    ans = gen.generate(
        _plan("How does Raft replicate logs?"),
        evidence,
        on_token=tokens.append,
    )

    assert isinstance(ans, GroundedAnswer)
    assert not ans.abstained
    assert ans.mode_used == "ollama"
    assert ans.evidence_level == "high"
    assert "[1]" in ans.answer
    assert "<think>" not in ans.answer
    assert len(ans.citations) == 1
    assert ans.citations[0]["rel_path"] == "distributed.md"
    assert len(ans.sentence_attribution) == 1
    assert ans.sentence_attribution[0] >= 0.85
    assert mock_ollama.stream_calls[0]["temperature"] == 0.1
    assert len(tokens) == 3

    # Also test generate_stream() SSE iterator
    events = list(gen.generate_stream(_plan("How does Raft replicate logs?"), evidence))
    assert any(e.type == "token" for e in events)
    assert events[-1].type == "final"
    assert isinstance(events[-1].result, GroundedAnswer)
    assert events[-1].result.evidence_level == "high"


def test_ollama_timeout_automatically_falls_back_to_extractive() -> None:
    evidence = [
        EvidencePassage(
            chunk_id="fw-1",
            parent_id="fw-p1",
            rel_path="graphs.md",
            heading_path="graphs.md > Floyd-Warshall",
            text="Floyd-Warshall detects a negative cycle when any diagonal entry dist[i][i] is less than zero.",
            score=0.9,
        )
    ]
    reranker = MockReranker(lambda q, p: 0.88 if "dist[i][i]" in p else 0.1)
    mock_ollama = MockOllamaClient(error=LLMClientError("Ollama request timed out"))

    gen = AnswerGenerator(
        config=GenerationConfig(mode="auto", ollama_model="qwen3:4b"),
        reranker=reranker,
        ollama_client=mock_ollama,
    )
    ans = gen.generate(_plan("How does Floyd-Warshall detect a negative cycle?"), evidence)

    assert not ans.abstained
    assert ans.mode_used == "extractive"
    assert ans.evidence_level == "high"
    assert "dist[i][i]" in ans.answer
    assert "[1]" in ans.answer


def test_ollama_http_streaming_ndjson_with_mock_transport() -> None:
    lines = [
        json.dumps({"message": {"content": "<think>secret</think>Hello "}, "done": False}),
        json.dumps({"message": {"content": "world [1]."}, "done": True}),
    ]
    body = ("\n".join(lines) + "\n").encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        assert payload["think"] is False
        assert payload["options"]["temperature"] == 0.1
        return httpx.Response(200, content=body)

    # Patch httpx.Client transport via monkeypatch-style subclass check using MockTransport
    transport = httpx.MockTransport(handler)
    client = OllamaChatLLM(model="qwen3:4b", host="http://ollama.test")
    orig_client = httpx.Client

    def _patched_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    httpx.Client = _patched_client  # type: ignore[misc,assignment]
    try:
        chunks = list(client.generate_stream([{"role": "user", "content": "hi"}]))
        assert "".join(chunks) == "Hello world [1]."
    finally:
        httpx.Client = orig_client  # type: ignore[misc]


# ---------------------------------------------------------------------------
# 2. CRAG three-way routing (Correct / Ambiguous / Incorrect)
# ---------------------------------------------------------------------------


def test_crag_incorrect_abstains_without_calling_ollama() -> None:
    evidence = [
        EvidencePassage(
            chunk_id="c1",
            rel_path="cooking.md",
            heading_path="cooking.md > Pasta",
            text="Boil salted water for ten minutes before adding pasta.",
            score=0.12,
        )
    ]
    reranker = MockReranker(lambda q, p: 0.11)
    mock_ollama = MockOllamaClient(response="Should never be called [1].")

    gen = AnswerGenerator(
        config=GenerationConfig(mode="ollama"),
        reranker=reranker,
        ollama_client=mock_ollama,
    )
    ans = gen.generate(_plan("How does Raft elect a leader?"), evidence)

    assert ans.abstained is True
    assert ans.evidence_level == "abstain"
    assert ans.citations == ()
    assert mock_ollama.generate_calls == []
    assert mock_ollama.stream_calls == []


def test_crag_ambiguous_produces_hedged_medium_and_names_uncovered_subqueries() -> None:
    # R3 F6 partial coverage: B+ tree vs LSM-Tree present, MVCC missing
    evidence = [
        EvidencePassage(
            chunk_id="stor-1",
            rel_path="storage.md",
            heading_path="storage.md > B+ Trees vs LSM-Trees",
            text="B+ trees optimize point reads and range scans in place, while LSM-Trees buffer writes sequentially in memory and flush sorted runs.",
            score=0.85,
        )
    ]
    sq1 = "Compare B+ trees and LSM-Trees"
    sq2 = "Explain MVCC"

    def scorer(q: str, p: str) -> float:
        if "MVCC" in q:
            return 0.08
        if "B+" in p or "LSM" in p:
            return 0.86
        return 0.1

    gen = AnswerGenerator(
        config=GenerationConfig(mode="extractive"),
        reranker=MockReranker(scorer),
    )
    ans = gen.generate(
        _plan(
            "Compare B+ trees and LSM-Trees, and explain MVCC.",
            sub_queries=(sq1, sq2),
        ),
        evidence,
    )

    assert not ans.abstained
    assert ans.evidence_level == "medium"  # NEVER high when a sub-query is uncovered
    assert ans.sub_query_coverage[sq1] is True
    assert ans.sub_query_coverage[sq2] is False
    assert "MVCC" in ans.answer
    assert "do not cover" in ans.answer.lower()
    assert "[1]" in ans.answer


# ---------------------------------------------------------------------------
# 3. R3 F6 multi-part queries: full coverage across multiple passages
# ---------------------------------------------------------------------------


def test_r3_f6_multipart_bplus_lsm_and_mvcc_full_coverage() -> None:
    evidence = [
        EvidencePassage(
            chunk_id="stor-1",
            parent_id="p-bplus",
            rel_path="storage.md",
            heading_path="storage.md > B+ Trees vs LSM-Trees",
            text="B+ trees optimize in-place reads, whereas LSM-Trees favor sequential write throughput through memtables and SSTables.",
            score=0.90,
        ),
        EvidencePassage(
            chunk_id="tx-1",
            parent_id="p-mvcc",
            rel_path="transactions.md",
            heading_path="transactions.md > MVCC",
            text="MVCC maintains multiple tuple versions so readers see a consistent snapshot without blocking concurrent writers.",
            score=0.88,
        ),
    ]
    sq1 = "Compare B+ trees and LSM-Trees"
    sq2 = "Explain MVCC"

    def scorer(q: str, p: str) -> float:
        ql, pl = q.lower(), p.lower()
        if "mvcc" in ql:
            return 0.90 if "mvcc" in pl else 0.12
        if "b+" in ql or "lsm" in ql:
            return 0.91 if "lsm" in pl else 0.15
        return 0.85

    gen = AnswerGenerator(
        config=GenerationConfig(mode="extractive"),
        reranker=MockReranker(scorer),
    )
    ans = gen.generate(
        _plan("Compare B+ trees and LSM-Trees, and explain MVCC.", sub_queries=(sq1, sq2)),
        evidence,
    )

    assert not ans.abstained
    assert ans.evidence_level == "high"
    assert ans.sub_query_coverage == {sq1: True, sq2: True}
    assert "LSM-Trees" in ans.answer
    assert "MVCC" in ans.answer
    assert "[1]" in ans.answer and "[2]" in ans.answer
    assert len(ans.citations) == 2


def test_r3_f6_multipart_jwt_session_cookies_and_pkce() -> None:
    evidence = [
        EvidencePassage(
            chunk_id="auth-1",
            parent_id="p-jwt",
            rel_path="auth.md",
            heading_path="auth.md > JWT vs Session Cookies",
            text="Session cookies allow immediate server-side revocation, while stateless JWTs avoid session store lookups at the cost of harder revocation.",
            score=0.89,
        ),
        EvidencePassage(
            chunk_id="auth-2",
            parent_id="p-pkce",
            rel_path="auth.md",
            heading_path="auth.md > OAuth 2.0 PKCE",
            text="PKCE binds the authorization code to a client-generated code verifier via a SHA-256 code challenge to stop interception attacks.",
            score=0.88,
        ),
    ]
    sq1 = "What are the trade-offs between JWT and session cookies?"
    sq2 = "How does PKCE work?"

    def scorer(q: str, p: str) -> float:
        ql, pl = q.lower(), p.lower()
        if "pkce" in ql:
            return 0.92 if "pkce" in pl else 0.1
        if "jwt" in ql or "cookie" in ql:
            return 0.90 if "jwt" in pl else 0.1
        return 0.85

    gen = AnswerGenerator(
        config=GenerationConfig(mode="extractive"),
        reranker=MockReranker(scorer),
    )
    ans = gen.generate(
        _plan(
            "What are the trade-offs between JWT and session cookies, and how does PKCE work?",
            sub_queries=(sq1, sq2),
        ),
        evidence,
    )

    assert not ans.abstained
    assert ans.evidence_level == "high"
    assert "JWT" in ans.answer and "PKCE" in ans.answer
    assert len(ans.citations) == 2


# ---------------------------------------------------------------------------
# 4. R3 F8 near-miss constraint conflicts (7-day vs 14-day JR Pass, EN & ZH)
# ---------------------------------------------------------------------------


def test_r3_f8_jr_pass_14_day_vs_7_day_abstains_with_mismatch() -> None:
    evidence = [
        EvidencePassage(
            chunk_id="jr-1",
            rel_path="japan_trip.md",
            heading_path="japan_trip.md > Rail",
            text="A 7-day JR Pass costs 50,000 yen for ordinary cars.",
            score=0.82,
        )
    ]
    reranker = MockReranker(lambda q, p: 0.78)
    mock_ollama = MockOllamaClient(response="A 7-day JR Pass costs 50,000 yen [1].")

    gen = AnswerGenerator(
        config=GenerationConfig(mode="ollama"),
        reranker=reranker,
        ollama_client=mock_ollama,
    )
    ans = gen.generate(
        _plan("What is the price of a 14-day JR Pass?", constraints=("14-day", "JR Pass")),
        evidence,
    )

    assert ans.abstained is True
    assert ans.evidence_level == "abstain"
    assert "14-day" in ans.answer
    assert "7-day" in ans.answer
    assert "50,000" not in ans.answer  # Never answer the wrong fact!


def test_r3_f8_chinese_14_day_vs_7_day_abstains_with_mismatch() -> None:
    evidence = [
        EvidencePassage(
            chunk_id="jr-zh",
            rel_path="travel.md",
            heading_path="travel.md > JR Pass",
            text="7天 JR Pass 普通车厢价格为 50,000 日元。",
            score=0.80,
        )
    ]
    gen = AnswerGenerator(
        config=GenerationConfig(mode="extractive"),
        reranker=MockReranker(lambda q, p: 0.75),
    )
    ans = gen.generate(
        _plan("14天 JR Pass 多少钱？", lang="zh", constraints=("14天",)),
        evidence,
    )

    assert ans.abstained is True
    assert ans.evidence_level == "abstain"
    assert "14天" in ans.answer
    assert "7天" in ans.answer


# ---------------------------------------------------------------------------
# 5. R3 F3 & F9 wrong-source & sentence-level attribution guard
# ---------------------------------------------------------------------------


def test_r3_f3_wrong_source_entity_missing_abstains() -> None:
    # R3 F3: Asked about Karatsuba, notes only returned int64 overflow
    evidence = [
        EvidencePassage(
            chunk_id="int-1",
            rel_path="numbers.md",
            heading_path="numbers.md > Integer Overflow",
            text="int32 和 int64 都有上限，64 位有符号整数最大值为 2^63 - 1。",
            score=0.55,
        )
    ]
    gen = AnswerGenerator(
        config=GenerationConfig(mode="extractive"),
        reranker=MockReranker(lambda q, p: 0.55),
    )
    ans = gen.generate(
        _plan("Karatsuba 算法的时间复杂度是多少？", lang="zh", constraints=("Karatsuba",)),
        evidence,
    )

    assert ans.abstained is True
    assert ans.evidence_level == "abstain"


def test_attribution_guard_drops_hallucinated_sentence_and_never_marks_wrong_source_high() -> None:
    evidence = [
        EvidencePassage(
            chunk_id="raft-elec",
            rel_path="raft.md",
            heading_path="raft.md > Election",
            text="Time is divided into monotonically increasing terms; each term begins with an election.",
            score=0.45,
        )
    ]

    def scorer(q: str, p: str) -> float:
        # Query asks about log replication, so passage score for query is only moderate (0.42 < 0.65).
        # Sentence 1 matches the passage (0.85), sentence 2 is a hallucination (0.05).
        if "monotonically" in q.lower():
            return 0.85
        if "paxos" in q.lower():
            return 0.05
        return 0.42

    mock_ollama = MockOllamaClient(
        response=(
            "Time is divided into monotonically increasing terms [1]. "
            "Paxos uses a two-phase acceptor quorum instead [1]."
        )
    )
    gen = AnswerGenerator(
        config=GenerationConfig(mode="ollama"),
        reranker=MockReranker(scorer),
        ollama_client=mock_ollama,
    )
    ans = gen.generate(_plan("How does Raft log replication work?"), evidence)

    assert "Paxos" not in ans.answer  # Hallucinated sentence dropped
    assert ans.evidence_level != "high"  # Never high when source relevance is moderate/wrong!
    assert len(ans.sentence_attribution) == 1


def test_attribution_guard_abstains_when_all_sentences_unsupported() -> None:
    evidence = [
        EvidencePassage(
            chunk_id="hash-1",
            rel_path="hashmap.md",
            heading_path="hashmap.md > Prehash",
            text="Prehashing maps arbitrary keys to integer indices modulo the bucket count.",
            score=0.72,
        )
    ]

    def scorer(q: str, p: str) -> float:
        # Generated sentence claims 0.75 which is NOT in the passage!
        if "0.75" in q:
            return 0.08
        if "default load factor" in q.lower():
            return 0.72
        return 0.10

    mock_ollama = MockOllamaClient(
        response="The default load factor of Java HashMap is 0.75 [1]."
    )
    gen = AnswerGenerator(
        config=GenerationConfig(mode="ollama"),
        reranker=MockReranker(scorer),
        ollama_client=mock_ollama,
    )
    ans = gen.generate(_plan("What is the default load factor of Java HashMap?"), evidence)

    assert ans.abstained is True
    assert ans.evidence_level == "abstain"
    assert ans.citations == ()


# ---------------------------------------------------------------------------
# 6. R3 F4, F7, F9, F15 extractive cleanliness: no mid-word, no Because, no irrelevant prepend
# ---------------------------------------------------------------------------


def test_extractive_never_starts_mid_word_or_with_connectors_or_pdf_subheading() -> None:
    assert is_mid_word_start("} \\text{做乘法时")
    assert is_mid_word_start("个 4 位二进制系统中工作")
    assert is_mid_word_start("broken lowercase fragment")
    assert not is_mid_word_start("epoll scales to many file descriptors.")

    assert strip_leading_connector("Because TCP delivers an ordered byte stream, one lost packet stalls all streams.") == (
        "TCP delivers an ordered byte stream, one lost packet stalls all streams."
    )
    assert strip_leading_connector("此外，哈希表在冲突严重时退化为链表。") == "哈希表在冲突严重时退化为链表。"

    assert strip_pdf_subheading_prefix(
        "Mesh nodes Put each mesh node halfway between the router and the dead zone.",
        heading_path="wifi.pdf > Mesh nodes",
    ) == "Put each mesh node halfway between the router and the dead zone."


def test_r3_f15_extractive_never_prepends_irrelevant_preceding_sentence() -> None:
    # R3 F15: Passage starts with an unrelated WAL sentence, followed by the exact idempotency sentence
    evidence = [
        EvidencePassage(
            chunk_id="sys-1",
            rel_path="systems.md",
            heading_path="systems.md > Reliability",
            text=(
                "Write-ahead logging appends every mutation to disk before updating data pages. "
                "Idempotency keys let servers deduplicate retried requests so executing the same payment twice has the same effect as once."
            ),
            score=0.90,
        )
    ]

    def scorer(q: str, p: str) -> float:
        if "idempotency" in p.lower() and "write-ahead" not in p.lower():
            return 0.94
        if "write-ahead" in p.lower() and "idempotency" not in p.lower():
            return 0.08
        return 0.85

    gen = AnswerGenerator(
        config=GenerationConfig(mode="extractive"),
        reranker=MockReranker(scorer),
    )
    ans = gen.generate(_plan("How do idempotency keys make retries safe?"), evidence)

    assert not ans.abstained
    assert "Idempotency keys" in ans.answer
    assert "Write-ahead logging" not in ans.answer
    assert "[1]" in ans.answer


def test_r3_f4_clean_sentences_handles_markdown_table_and_latex_fragments() -> None:
    raw = (
        "} \\text{做乘法时}\n\n"
        "```python\n# code comment\nprint(1)\n```\n\n"
        "| Structure | Average Lookup |\n"
        "| --- | --- |\n"
        "| Hash Table | O(1) |\n"
        "| Balanced BST | O(log n) |\n\n"
        "Balanced BSTs are preferable when you need ordered traversal or range queries."
    )
    sents = extract_clean_sentences(raw)
    assert all("\\text" not in s and "```" not in s and "print(1)" not in s for s in sents)
    assert any("Structure: Hash Table; Average Lookup: O(1)." in s for s in sents)
    assert any("ordered traversal or range queries" in s for s in sents)


# ---------------------------------------------------------------------------
# 7. Optional real-Ollama integration test (skipped when Ollama isn't running)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.environ.get("RAG_RUN_OLLAMA_TESTS") != "1",
    reason="Set RAG_RUN_OLLAMA_TESTS=1 with a running Ollama server to run live integration test",
)
def test_real_ollama_end_to_end_grounded_generation() -> None:
    model = os.environ.get("OLLAMA_MODEL", "qwen3:4b")
    ollama = OllamaChatLLM(model=model, temperature=0.1, disable_thinking=True, timeout_sec=120.0)
    if not ollama.is_available():
        pytest.skip("Local Ollama server is not reachable")

    evidence = [
        EvidencePassage(
            chunk_id="k-1",
            rel_path="algorithms.md",
            heading_path="algorithms.md > Karatsuba Multiplication",
            text=(
                "Karatsuba's algorithm reduces the multiplication of two n-digit numbers "
                "from 4 recursive multiplications to 3 recursive multiplications, yielding O(n^1.585) time complexity."
            ),
            score=0.92,
        )
    ]
    gen = AnswerGenerator(
        config=GenerationConfig(mode="ollama", ollama_model=model, temperature=0.1, max_tokens=160, timeout_sec=120.0),
        ollama_client=ollama,
    )
    ans = gen.generate(
        _plan("How many multiplications does Karatsuba's algorithm use and what is its time complexity?"),
        evidence,
    )
    assert not ans.abstained
    assert ans.mode_used == "ollama"
    assert "[1]" in ans.answer
    assert "<think>" not in ans.answer
    assert "3" in ans.answer
