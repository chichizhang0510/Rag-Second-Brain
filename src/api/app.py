"""FastAPI REST API + accessible local Web UI for Rag-Second-Brain."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from src.api.suggestions import (
    _clean_heading_for_chip as _clean_heading_for_chip,
)
from src.api.suggestions import (
    _is_good_chip_heading as _is_good_chip_heading,
)
from src.api.suggestions import (
    generate_verified_corpus_suggestions,
    load_cached_suggestions,
    save_cached_suggestions,
)
from src.augment.builder import build_augmented
from src.augment.citations import renumber_citations, verify_citations
from src.augment.sanitize import clean_text_for_display
from src.augment.types import AugmentOptions
from src.config.settings import RagSettings, get_settings
from src.contracts import GroundedAnswer
from src.embeddings.factory import create_embedding_provider
from src.embeddings.protocol import EmbeddingProvider
from src.evaluation.benchmark_format import enrich_benchmark_results
from src.index.corpus import ChunkIndex
from src.index.store import PersistentIndexStore
from src.ingest.pipeline import SUPPORTED_EXTENSIONS, count_unsupported_files
from src.ingest.text_loader import read_text_with_encoding
from src.llm_client.exceptions import LLMClientError, LLMConfigurationError
from src.llm_client.factory import create_llm_provider
from src.llm_client.local_extractive import (
    DEFAULT_ABSTAIN_THRESHOLD,
    HIGH_EVIDENCE_THRESHOLD,
    LocalExtractiveLLM,
)
from src.retrieve.followup import resolve_followup_query
from src.retrieve.pipeline import retrieve_from_index
from src.retrieve.types import RetrievalConfig, RetrievalFilter

_UI_HTML_PATH = Path(__file__).resolve().parent.parent / "ui" / "index.html"
_VALID_FILE_TYPES = frozenset({"md", "pdf", "txt"})
_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="7" fill="#131722"/>'
    '<circle cx="12" cy="14" r="5" fill="none" stroke="#60a5fa" stroke-width="2.4"/>'
    '<circle cx="20" cy="14" r="5" fill="none" stroke="#34d399" stroke-width="2.4"/>'
    '<path d="M10 22h12" stroke="#e8ecf4" stroke-width="2.2" stroke-linecap="round"/>'
    "</svg>"
)


def _default_answer_mode(settings: RagSettings) -> str:
    if settings.openai_api_key:
        return "openai"
    if settings.ollama_model:
        return "ollama"
    return "extractive"


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)

_SAMPLE_CORPUS_FILES = frozenset({
    "01_distributed_systems.md",
    "07_bilingual_ai_infra_notes.md",
    "08_security_auth_handbook.pdf",
})

_SAMPLE_CORPUS_QUESTIONS: list[dict[str, str]] = [
    {"label": "How does Raft elect a leader?", "query": "How does Raft elect a leader?"},
    {"label": "KV Cache 如何加速推理？", "query": "KV Cache 是如何加速 Transformer 推理的？"},
    {"label": "FlashAttention (EN↔中文)", "query": "How does FlashAttention reduce GPU memory traffic?"},
    {"label": "Unanswerable demo", "query": "What is the best recipe for chocolate cake?"},
]


def _is_sample_corpus(kb_dir: Path, doc_paths: set[str]) -> bool:
    return kb_dir.name == "sample_corpus" and bool(doc_paths & _SAMPLE_CORPUS_FILES)


def _label_from_calibrated_score(prob: float, *, abstained: bool, is_cited: bool) -> str:
    if abstained:
        return "Medium" if prob >= DEFAULT_ABSTAIN_THRESHOLD else "Low"
    if prob >= HIGH_EVIDENCE_THRESHOLD:
        return "High"
    if prob >= DEFAULT_ABSTAIN_THRESHOLD or is_cited:
        return "Medium"
    return "Low"


def _compute_true_relevance_labels(
    question: str,
    hits: list,
    *,
    cited_set: set[int],
    abstained: bool,
    embedding_provider: EmbeddingProvider,
    calibrated_scores: list[float] | None = None,
) -> list[str]:
    """Compute per-source relevance labels from calibrated cross-encoder scores (or fallback similarity)."""
    if not hits:
        return []
    if calibrated_scores is not None and len(calibrated_scores) == len(hits):
        return [
            _label_from_calibrated_score(prob, abstained=abstained, is_cited=(idx in cited_set))
            for idx, prob in enumerate(calibrated_scores, start=1)
        ]
    from src.embeddings.hash_provider import HashEmbeddingProvider
    from src.retrieve.tokenize import tokenize

    q_toks = set(tokenize(question))
    use_sem = not isinstance(embedding_provider, HashEmbeddingProvider)
    sims: list[float] = [0.0] * len(hits)
    if use_sem:
        texts = [question] + [f"{h.heading} {clean_text_for_display(h.text, max_chars=800)}" for h in hits]
        vecs = embedding_provider.embed(texts)
        q_vec = vecs[0]
        sims = [float(x) for x in (vecs[1:] @ q_vec)]

    labels: list[str] = []
    for idx, hit in enumerate(hits, start=1):
        is_cited = idx in cited_set
        h_toks = set(tokenize(f"{hit.heading} {hit.text}"))
        lex = len(q_toks & h_toks) / max(1, len(q_toks)) if q_toks else 0.0
        rel = (0.75 * sims[idx - 1] + 0.25 * lex) if use_sem else lex

        if abstained:
            # When the system abstained, no passage had sufficient evidence to be High
            label = "Medium" if (use_sem and rel >= 0.45) else "Low"
        elif is_cited:
            if (use_sem and rel >= 0.50) or (not use_sem and rel >= 0.35):
                label = "High"
            elif (use_sem and rel >= 0.36) or (not use_sem and rel >= 0.18):
                label = "Medium"
            else:
                label = "Low"
        else:
            # Uncited passages require a genuinely strong match to be High
            if (use_sem and rel >= 0.62) or (not use_sem and rel >= 0.50):
                label = "High"
            elif (use_sem and rel >= 0.44) or (not use_sem and rel >= 0.25):
                label = "Medium"
            else:
                label = "Low"
        labels.append(label)
    return labels


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)
    query: str | None = None
    mode: str = Field(default="hybrid", pattern="^(bm25|dense|hybrid)$")
    top_k: int = Field(default=5, ge=1, le=20)
    enable_rerank: bool = False
    language: str = Field(default="auto", pattern="^(auto|en|zh)$")
    llm_backend: str = Field(default="auto", pattern="^(auto|local|ollama|openai)$")
    source_contains: str | None = None
    file_types: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    heading_contains: str | None = None
    history: list[dict[str, str]] = Field(default_factory=list)

    @field_validator("question")
    @classmethod
    def _question_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Question must not be blank.")
        return v.strip()

    @field_validator("file_types")
    @classmethod
    def _validate_file_types(cls, v: list[str]) -> list[str]:
        cleaned = []
        for ft in v:
            norm = ft.strip().lower().lstrip(".")
            if not norm:
                continue
            if norm not in _VALID_FILE_TYPES:
                raise ValueError(
                    f"Unsupported file_type {ft!r}. Valid values: {', '.join(sorted(_VALID_FILE_TYPES))}."
                )
            cleaned.append(norm)
        return cleaned


class CitationOut(BaseModel):
    index: int
    chunk_id: str
    source: str
    rel_path: str
    heading_path: str
    start_line: int
    end_line: int
    score: float
    relevance: str
    cited: bool
    channels: list[str]
    file_type: str
    tags: list[str]
    page: int | None
    snippet: str
    full_text: str


class QueryResponse(BaseModel):
    question: str
    resolved_question: str | None = None
    answer: str
    llm_backend: str
    mode_used: Literal["ollama", "extractive"] = "extractive"
    mode: str
    reranked: bool
    grounded: bool
    evidence_strength: str
    evidence_level: Literal["high", "medium", "abstain"] = "abstain"
    citation_precision: float
    abstained: bool
    cited_indices: list[int]
    sentence_attribution: list[float] = Field(default_factory=list)
    sub_query_coverage: dict[str, bool] = Field(default_factory=dict)
    latency_ms: dict[str, float] = Field(default_factory=dict)
    retrieval_ms: float
    generation_ms: float
    total_ms: float
    citations: list[CitationOut]


def to_grounded_answer(resp: QueryResponse) -> GroundedAnswer:
    """Project a QueryResponse onto the shared GroundedAnswer contract."""
    return GroundedAnswer(
        answer=resp.answer,
        abstained=resp.abstained,
        evidence_level=resp.evidence_level,
        mode_used=resp.mode_used,
        citations=tuple(
            {
                "index": c.index,
                "rel_path": c.rel_path,
                "heading_path": c.heading_path,
                "snippet": c.snippet,
                "score": c.score,
            }
            for c in resp.citations
        ),
        sentence_attribution=tuple(resp.sentence_attribution),
        sub_query_coverage=dict(resp.sub_query_coverage),
        latency_ms=dict(resp.latency_ms),
    )


class SkippedFileOut(BaseModel):
    rel_path: str
    reason: str


class EncodingWarningOut(BaseModel):
    rel_path: str
    warning: str


class IngestRequest(BaseModel):
    force_rebuild: bool = False


class IngestResponse(BaseModel):
    added_files: int
    updated_files: int
    unchanged_files: int
    removed_files: int
    total_files: int
    total_chunks: int
    embedded_chunks: int
    elapsed_ms: float
    rebuilt_all: bool
    skipped_files: list[SkippedFileOut] = Field(default_factory=list)
    encoding_warnings: list[EncodingWarningOut] = Field(default_factory=list)


class AppState:
    def __init__(
        self,
        *,
        kb_dir: Path,
        index_dir: Path,
        embedding_provider: EmbeddingProvider,
        embedding_model_id: str,
        settings: RagSettings,
    ) -> None:
        self.kb_dir = kb_dir.resolve()
        self.store = PersistentIndexStore(index_dir)
        self.embedding_provider = embedding_provider
        self.embedding_model_id = embedding_model_id
        self.settings = settings
        self.index: ChunkIndex = ChunkIndex(chunks=[])
        self._suggestions_cache_key: tuple[str, int, str] | None = None
        self._suggestions_cache: list[dict[str, str]] = []
        self._ensure_loaded()

    def _ensure_loaded(self) -> None:
        if not self.store.exists():
            self.store.sync_directory(
                self.kb_dir,
                embedding_provider=self.embedding_provider,
                embedding_model_id=self.embedding_model_id,
                max_chunk_chars=self.settings.max_chunk_chars,
                overlap_chars=self.settings.chunk_overlap_chars,
            )
        self.index = self.store.load_index(embedding_provider=self.embedding_provider)

    def sync(self, *, force_rebuild: bool = False) -> IngestResponse:
        stats = self.store.sync_directory(
            self.kb_dir,
            embedding_provider=self.embedding_provider,
            embedding_model_id=self.embedding_model_id,
            max_chunk_chars=self.settings.max_chunk_chars,
            overlap_chars=self.settings.chunk_overlap_chars,
            force_rebuild=force_rebuild,
        )
        self.index = self.store.load_index(embedding_provider=self.embedding_provider)
        return IngestResponse(
            added_files=stats.added_files,
            updated_files=stats.updated_files,
            unchanged_files=stats.unchanged_files,
            removed_files=stats.removed_files,
            total_files=stats.total_files,
            total_chunks=stats.total_chunks,
            embedded_chunks=stats.embedded_chunks,
            elapsed_ms=round(stats.elapsed_ms, 2),
            rebuilt_all=stats.rebuilt_all,
            skipped_files=[
                SkippedFileOut(rel_path=s.rel_path, reason=s.reason)
                for s in stats.skipped_files
            ],
            encoding_warnings=[
                EncodingWarningOut(rel_path=w.rel_path, warning=w.warning)
                for w in stats.encoding_warnings
            ],
        )


def create_app(
    *,
    kb_dir: Path | None = None,
    index_dir: Path | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    embedding_model_id: str | None = None,
    settings: RagSettings | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    repo_root = cfg.repo_root
    if kb_dir is not None:
        resolved_kb = kb_dir.resolve()
    else:
        sample = repo_root / "sample_corpus"
        kb = repo_root / "knowledge_base"
        resolved_kb = (sample if sample.is_dir() else kb).resolve()
    resolved_index = (index_dir or cfg.index_dir or (repo_root / ".rag_index")).resolve()

    if embedding_provider is None:
        embedding_provider = create_embedding_provider(
            cfg.embedding_provider,
            model=cfg.embedding_model,
        )
    model_id = embedding_model_id or f"{cfg.embedding_provider}:{cfg.embedding_model}"

    state = AppState(
        kb_dir=resolved_kb,
        index_dir=resolved_index,
        embedding_provider=embedding_provider,
        embedding_model_id=model_id,
        settings=cfg,
    )

    app = FastAPI(
        title="Rag-Second-Brain API",
        version="1.1.0",
        description="Local-first bilingual hybrid RAG over Markdown, PDF, and text notes.",
    )
    app.state.rag = state

    @app.get("/", response_class=HTMLResponse)
    def serve_ui() -> HTMLResponse:
        if not _UI_HTML_PATH.is_file():
            raise HTTPException(status_code=404, detail="UI bundle not found")
        return HTMLResponse(_UI_HTML_PATH.read_text(encoding="utf-8"))

    @app.get("/favicon.ico")
    def favicon() -> Response:
        return Response(content=_FAVICON_SVG, media_type="image/svg+xml")

    @app.get("/api/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "chunks": len(state.index),
            "embedding_model": state.embedding_model_id,
            "kb_dir": str(state.kb_dir),
            "answer_mode": _default_answer_mode(state.settings),
            "ollama_model": state.settings.ollama_model or "",
        }

    @app.get("/api/stats")
    def stats() -> dict[str, object]:
        meta = state.store.get_meta()
        docs = state.store.list_documents()
        stale = state.store.check_staleness(state.kb_dir)
        all_tags = sorted({t for d in docs for t in d.tags})
        file_types = sorted({d.file_type for d in docs})
        skipped_files: list[dict[str, str]] = []
        raw_skipped = meta.get("skipped_files_json")
        if raw_skipped:
            try:
                skipped_files = json.loads(raw_skipped)
            except Exception:
                skipped_files = []
        encoding_warnings: list[dict[str, str]] = []
        raw_enc_warn = meta.get("encoding_warnings_json")
        if raw_enc_warn:
            try:
                encoding_warnings = json.loads(raw_enc_warn)
            except Exception:
                encoding_warnings = []
        unsupported_count = count_unsupported_files(state.kb_dir)
        is_empty = len(state.index) == 0
        empty_reason = ""
        if is_empty:
            exts = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            if unsupported_count > 0:
                empty_reason = f"Index is empty: found {unsupported_count} unsupported file(s), but no supported files ({exts}) in {state.kb_dir.name}."
            else:
                empty_reason = f"Index is empty: no supported files ({exts}) found in {state.kb_dir.name}."
        doc_rel_paths = {d.rel_path for d in docs}
        is_sample = _is_sample_corpus(state.kb_dir, doc_rel_paths)
        if is_sample:
            sample_questions = _SAMPLE_CORPUS_QUESTIONS
        else:
            cache_key = (str(state.kb_dir), len(state.index), meta.get("updated_at", ""))
            cache_key_str = "|".join([str(state.kb_dir), str(len(state.index)), meta.get("updated_at", ""), state.embedding_model_id])
            if state._suggestions_cache_key != cache_key:
                cached = load_cached_suggestions(state.store.index_dir, cache_key_str)
                if cached is not None:
                    state._suggestions_cache = cached
                else:
                    state._suggestions_cache = generate_verified_corpus_suggestions(
                        state.index,
                        state.embedding_provider,
                        state.settings,
                    )
                    save_cached_suggestions(state.store.index_dir, cache_key_str, state._suggestions_cache)
                state._suggestions_cache_key = cache_key
            sample_questions = state._suggestions_cache
        return {
            "kb_dir": str(state.kb_dir),
            "kb_name": state.kb_dir.name,
            "index_dir": str(state.store.index_dir),
            "embedding_model": state.embedding_model_id,
            "answer_mode": _default_answer_mode(state.settings),
            "ollama_model": state.settings.ollama_model or "",
            "total_documents": len(docs),
            "total_chunks": len(state.index),
            "file_types": file_types,
            "tags": all_tags,
            "skipped_files": skipped_files,
            "encoding_warnings": encoding_warnings,
            "is_empty": is_empty,
            "empty_reason": empty_reason,
            "is_sample_corpus": is_sample,
            "sample_questions": sample_questions,
            "staleness": {
                "is_stale": stale.is_stale,
                "added_count": stale.added_count,
                "modified_count": stale.modified_count,
                "removed_count": stale.removed_count,
            },
            "meta": {k: v for k, v in meta.items() if k != "skipped_files_json"},
            "documents": [
                {
                    "rel_path": d.rel_path,
                    "file_type": d.file_type,
                    "tags": list(d.tags),
                    "chunk_count": d.chunk_count,
                    "indexed_at": d.indexed_at,
                }
                for d in docs
            ],
        }

    @app.get("/api/source")
    def get_source(rel_path: str = Query(..., min_length=1)) -> dict[str, object]:
        candidate = (state.kb_dir / rel_path).resolve()
        try:
            candidate.relative_to(state.kb_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid source path.") from exc
        if not candidate.is_file():
            raise HTTPException(status_code=404, detail=f"Source file not found: {rel_path}")
        suffix = candidate.suffix.lower()
        if suffix == ".pdf":
            from src.ingest.pdf_loader import split_pdf_file

            try:
                chunks = split_pdf_file(candidate)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            content = "\n\n".join(f"--- Page {c.page} ---\n{c.text}" for c in chunks)
            return {"rel_path": rel_path, "file_type": "pdf", "content": content[:24000]}
        text, enc_warning = read_text_with_encoding(candidate)
        return {"rel_path": rel_path, "file_type": suffix.lstrip(".") or "txt", "content": text[:24000], "encoding_warning": enc_warning}

    @app.get("/api/eval")
    def get_eval_results() -> dict[str, object]:
        eval_path = repo_root / "eval" / "benchmark_results.json"
        if not eval_path.is_file():
            return {"available": False, "results": []}
        try:
            data = json.loads(eval_path.read_text(encoding="utf-8"))
        except Exception:
            return {"available": False, "results": []}
        return {"available": True, "results": enrich_benchmark_results(data) if isinstance(data, list) else data}

    @app.post("/api/ingest", response_model=IngestResponse)
    def ingest(req: IngestRequest) -> IngestResponse:
        try:
            return state.sync(force_rebuild=req.force_rebuild)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Indexing failed: {exc}") from exc

    @app.post("/api/query", response_model=QueryResponse)
    def query(req: QueryRequest) -> QueryResponse:
        t_start = time.perf_counter()
        filt = RetrievalFilter(
            source_contains=req.source_contains,
            file_types=tuple(req.file_types),
            heading_contains=req.heading_contains,
            tags=tuple(req.tags),
        )
        from src.embeddings.hash_provider import HashEmbeddingProvider

        use_ce_pool = (
            req.llm_backend in {"auto", "local"}
            and not isinstance(state.embedding_provider, HashEmbeddingProvider)
            and not req.enable_rerank
        )
        fetch_k = max(req.top_k, 14 if len(state.index) > 100 else 8) if use_ce_pool else req.top_k
        rcfg = RetrievalConfig(
            top_k=fetch_k,
            mode=req.mode,
            enable_rerank=req.enable_rerank,
            rerank_backend=state.settings.rerank_backend,
            rerank_model=state.settings.rerank_model,
            filter=None if filt.is_empty() else filt,
        )

        lang = ("zh" if _has_cjk(req.question) else "en") if req.language == "auto" else req.language
        if len(state.index) == 0:
            exts = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            empty_msg = (
                f"当前知识库索引为空（目录 {state.kb_dir.name} 中没有受支持的 {exts} 笔记文件）。请先添加笔记并点击同步。"
                if lang == "zh"
                else f"The knowledge base index is empty — no supported files ({exts}) were found in {state.kb_dir.name}. Add notes and click Sync."
            )
            return QueryResponse(
                question=req.question,
                answer=empty_msg,
                llm_backend=req.llm_backend,
                mode=req.mode,
                reranked=req.enable_rerank,
                grounded=False,
                evidence_strength="none",
                citation_precision=1.0,
                abstained=True,
                cited_indices=[],
                retrieval_ms=0.0,
                generation_ms=0.0,
                total_ms=round((time.perf_counter() - t_start) * 1000.0, 2),
                citations=[],
            )

        history_pairs = [
            (str(h.get("question", "")), str(h.get("answer", "")))
            for h in req.history[-4:]
            if h.get("question")
        ]
        effective_q = resolve_followup_query(req.question, history_pairs)
        resolved_q = effective_q if effective_q != req.question else None

        t_ret0 = time.perf_counter()
        try:
            hits = retrieve_from_index(
                req.query or effective_q,
                state.index,
                rcfg,
                embedding_provider=state.embedding_provider,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Retrieval failed: {exc}") from exc
        retrieval_ms = (time.perf_counter() - t_ret0) * 1000.0

        messages, citations = build_augmented(
            hits,
            effective_q,
            AugmentOptions(language=lang),
        )

        t_gen0 = time.perf_counter()
        try:
            backend_name, llm = create_llm_provider(
                req.llm_backend,
                settings=state.settings,
                embedding_provider=state.embedding_provider,
            )
            answer = llm.generate(messages)
        except LLMConfigurationError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"{exc} Switch LLM backend to 'local' for zero-key answers.",
            ) from exc
        except (LLMClientError, ValueError, RuntimeError) as exc:
            raise HTTPException(
                status_code=502,
                detail=f"LLM backend ({req.llm_backend}) unavailable: {exc}",
            ) from exc
        generation_ms = (time.perf_counter() - t_gen0) * 1000.0

        # Renumber citations [1..n] in order of appearance and reorder sources by calibrated score
        raw_passage_scores = (
            llm.last_passage_scores if isinstance(llm, LocalExtractiveLLM) else {}
        )
        score_order = (
            sorted(
                range(1, len(citations) + 1),
                key=lambda i: raw_passage_scores.get(i, 0.0),
                reverse=True,
            )
            if raw_passage_scores
            else None
        )
        answer, new_order = renumber_citations(answer, len(citations), score_order=score_order)
        kept_order = new_order[: req.top_k]
        hits = [hits[i - 1] for i in kept_order]
        citations = [citations[i - 1] for i in kept_order]
        ordered_cal_scores = (
            [raw_passage_scores.get(i, 0.0) for i in kept_order]
            if raw_passage_scores
            else None
        )

        ver = verify_citations(answer, num_sources=len(citations))
        strength = (
            llm.last_evidence_strength
            if isinstance(llm, LocalExtractiveLLM)
            else ("none" if ver.is_abstention else "high")
        )
        cited_set = set(ver.valid_indices)
        total_ms = (time.perf_counter() - t_start) * 1000.0
        rel_labels = _compute_true_relevance_labels(
            req.question,
            hits,
            cited_set=cited_set,
            abstained=ver.is_abstention,
            embedding_provider=state.embedding_provider,
            calibrated_scores=ordered_cal_scores,
        )

        citation_outs: list[CitationOut] = []
        for idx, (cit, hit, rel_lbl) in enumerate(zip(citations, hits, rel_labels, strict=True), start=1):
            clean_full = clean_text_for_display(hit.text)
            citation_outs.append(
                CitationOut(
                    index=idx,
                    chunk_id=cit.chunk_id,
                    source=cit.source,
                    rel_path=cit.rel_path or hit.rel_path or cit.source,
                    heading_path=cit.heading_path,
                    start_line=cit.start_line,
                    end_line=cit.end_line,
                    score=round(hit.score, 4),
                    relevance=rel_lbl,
                    cited=(idx in cited_set),
                    channels=list(hit.channels),
                    file_type=hit.file_type,
                    tags=list(hit.tags),
                    page=hit.page,
                    snippet=clean_text_for_display(hit.text, max_chars=420),
                    full_text=clean_full,
                )
            )

        mode_used: Literal["ollama", "extractive"] = "ollama" if backend_name == "ollama" else "extractive"
        if ver.is_abstention:
            evidence_level: Literal["high", "medium", "abstain"] = "abstain"
        elif strength == "high":
            evidence_level = "high"
        else:
            evidence_level = "medium"
        sub_query_key = (resolved_q or req.question).strip()
        sub_query_coverage = {sub_query_key: not ver.is_abstention} if sub_query_key else {}
        latency_breakdown = {
            "query_plan": 0.0,
            "retrieve": round(retrieval_ms, 2),
            "rerank": 0.0,
            "generate": round(generation_ms, 2),
            "verify": round(max(0.0, total_ms - retrieval_ms - generation_ms), 2),
        }

        return QueryResponse(
            question=req.question,
            resolved_question=resolved_q,
            answer=answer,
            llm_backend=backend_name,
            mode_used=mode_used,
            mode=req.mode,
            reranked=req.enable_rerank,
            grounded=(ver.grounded and not ver.is_abstention and strength != "low"),
            evidence_strength=strength,
            evidence_level=evidence_level,
            citation_precision=round(ver.citation_precision, 3),
            abstained=ver.is_abstention,
            cited_indices=sorted(cited_set),
            sentence_attribution=[],
            sub_query_coverage=sub_query_coverage,
            latency_ms=latency_breakdown,
            retrieval_ms=round(retrieval_ms, 2),
            generation_ms=round(generation_ms, 2),
            total_ms=round(total_ms, 2),
            citations=citation_outs,
        )

    @app.post("/api/query/stream")
    def query_stream(req: QueryRequest) -> StreamingResponse:
        """SSE streaming endpoint emitting meta, delta, and GroundedAnswer-aligned done events."""
        def _event_stream() -> Iterator[str]:
            try:
                resp = query(req)
                meta_payload = {
                    "mode_used": resp.mode_used,
                    "llm_backend": resp.llm_backend,
                    "resolved_question": resp.resolved_question,
                    "evidence_level": resp.evidence_level,
                }
                yield f"event: meta\ndata: {json.dumps(meta_payload, ensure_ascii=False)}\n\n"
                text = resp.answer
                chunk_size = 48
                for i in range(0, len(text), chunk_size):
                    yield f"event: delta\ndata: {json.dumps({'text': text[i:i + chunk_size]}, ensure_ascii=False)}\n\n"
                yield f"event: done\ndata: {resp.model_dump_json()}\n\n"
            except HTTPException as exc:
                yield f"event: error\ndata: {json.dumps({'detail': str(exc.detail), 'status_code': exc.status_code}, ensure_ascii=False)}\n\n"
            except Exception as exc:
                yield f"event: error\ndata: {json.dumps({'detail': str(exc), 'status_code': 500}, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app
