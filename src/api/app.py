"""FastAPI REST API + accessible local Web UI for Rag-Second-Brain."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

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
    generate_verified_store_suggestions,
    load_cached_suggestions,
    save_cached_suggestions,
)
from src.augment.citations import verify_citations
from src.augment.sanitize import clean_text_for_display
from src.config.settings import RagSettings, get_settings
from src.contracts import GroundedAnswer
from src.embeddings.factory import create_embedding_provider
from src.embeddings.protocol import EmbeddingProvider
from src.evaluation.benchmark_format import enrich_benchmark_results
from src.index.hybrid_store import RetrievedCandidate, SQLiteHybridIndexStore
from src.ingest.paths import sanitize_ingest_message
from src.ingest.pipeline import SUPPORTED_EXTENSIONS, count_unsupported_files
from src.ingest.text_loader import read_text_with_encoding
from src.llm_client.exceptions import LLMClientError, LLMConfigurationError
from src.pipeline import PipelineResult, RagPipeline
from src.query.planner import validate_query_text
from src.query.types import QueryInputError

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


def _relevance_label(score: float, *, abstained: bool, is_cited: bool) -> str:
    if abstained:
        return "Medium" if score >= 0.35 else "Low"
    if score >= 0.60 or (is_cited and score >= 0.45):
        return "High"
    if score >= 0.30 or is_cited:
        return "Medium"
    return "Low"



def _label_from_calibrated_score(prob: float, *, abstained: bool, is_cited: bool) -> str:
    if abstained:
        return "Medium" if prob >= 0.35 else "Low"
    if prob >= 0.60:
        return "High"
    if prob >= 0.35 or is_cited:
        return "Medium"
    return "Low"


def _compute_true_relevance_labels(
    question: str,
    hits: list[Any],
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
            label = "Medium" if (use_sem and rel >= 0.45) else "Low"
        elif is_cited:
            if (use_sem and rel >= 0.50) or (not use_sem and rel >= 0.35):
                label = "High"
            elif (use_sem and rel >= 0.36) or (not use_sem and rel >= 0.18):
                label = "Medium"
            else:
                label = "Low"
        else:
            if (use_sem and rel >= 0.62) or (not use_sem and rel >= 0.50):
                label = "High"
            elif (use_sem and rel >= 0.44) or (not use_sem and rel >= 0.25):
                label = "Medium"
            else:
                label = "Low"
        labels.append(label)
    return labels


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=1)
    query: str | None = None
    mode: str = Field(default="hybrid", pattern="^(bm25|dense|hybrid)$")
    top_k: int = Field(default=5, ge=1, le=20)
    enable_rerank: bool | None = None
    language: str = Field(default="auto", pattern="^(auto|en|zh)$")
    llm_backend: str = Field(default="auto", pattern="^(auto|local|ollama|openai)$")
    source_contains: str | None = None
    file_types: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    heading_contains: str | None = None
    history: list[dict[str, Any]] = Field(default_factory=list)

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
    low_confidence_candidates: list[CitationOut] = Field(default_factory=list)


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


def _build_filters(req: QueryRequest) -> dict[str, object] | None:
    filters: dict[str, object] = {}
    if req.source_contains:
        filters["source_contains"] = req.source_contains
    if req.file_types:
        filters["file_types"] = list(req.file_types)
    if req.heading_contains:
        filters["heading_contains"] = req.heading_contains
    if req.tags:
        filters["tags"] = list(req.tags)
    return filters or None


def _pipeline_result_to_response(req: QueryRequest, result: PipelineResult) -> QueryResponse:
    grounded = result.grounded
    cand_by_id: dict[str, RetrievedCandidate] = {c.chunk.chunk_id: c for c in result.candidates}
    cand_by_path_heading: dict[tuple[str, str], RetrievedCandidate] = {
        (c.chunk.rel_path, c.chunk.heading_path): c for c in result.candidates
    }

    citation_outs: list[CitationOut] = []
    seen_chunk_ids: set[str] = set()
    cited_indices: list[int] = []

    for idx, cit in enumerate(grounded.citations, start=1):
        cid = str(cit.get("chunk_id") or "")
        rel_path = str(cit.get("rel_path") or "")
        heading_path = str(cit.get("heading_path") or rel_path)
        cand = cand_by_id.get(cid) or cand_by_path_heading.get((rel_path, heading_path))
        score_raw = cit.get("score", cand.score if cand else 0.0)
        score = float(score_raw) if isinstance(score_raw, (int, float)) else 0.0
        if cand is not None:
            rec = cand.chunk
            seen_chunk_ids.add(rec.chunk_id)
            full_text = clean_text_for_display(rec.parent_text or rec.text)
            snippet = str(cit.get("snippet") or clean_text_for_display(rec.text, max_chars=420))
            citation_outs.append(
                CitationOut(
                    index=idx,
                    chunk_id=rec.chunk_id,
                    source=rec.rel_path.rsplit("/", 1)[-1],
                    rel_path=rec.rel_path,
                    heading_path=rec.heading_path,
                    start_line=rec.start_line,
                    end_line=rec.end_line,
                    score=round(score, 4),
                    relevance=_relevance_label(score, abstained=grounded.abstained, is_cited=True),
                    cited=True,
                    channels=list(cand.channels),
                    file_type=rec.file_type,
                    tags=list(rec.tags),
                    page=rec.page_number,
                    snippet=snippet,
                    full_text=full_text,
                )
            )
        else:
            snippet = str(cit.get("snippet") or "")
            citation_outs.append(
                CitationOut(
                    index=idx,
                    chunk_id=cid or f"cit-{idx}",
                    source=rel_path.rsplit("/", 1)[-1] if rel_path else f"source-{idx}",
                    rel_path=rel_path,
                    heading_path=heading_path,
                    start_line=0,
                    end_line=0,
                    score=round(score, 4),
                    relevance=_relevance_label(score, abstained=grounded.abstained, is_cited=True),
                    cited=True,
                    channels=["hybrid"],
                    file_type=rel_path.rsplit(".", 1)[-1] if "." in rel_path else "md",
                    tags=[],
                    page=None,
                    snippet=snippet,
                    full_text=snippet,
                )
            )
        cited_indices.append(idx)

    low_confidence_outs: list[CitationOut] = []
    if grounded.abstained:
        # On abstention, never attach irrelevant passages as citations; expose separately for diagnostics.
        citation_outs = []
        cited_indices = []
        for cand in result.candidates[: req.top_k]:
            rec = cand.chunk
            idx = len(low_confidence_outs) + 1
            low_confidence_outs.append(
                CitationOut(
                    index=idx,
                    chunk_id=rec.chunk_id,
                    source=rec.rel_path.rsplit("/", 1)[-1],
                    rel_path=rec.rel_path,
                    heading_path=rec.heading_path,
                    start_line=rec.start_line,
                    end_line=rec.end_line,
                    score=round(cand.score, 4),
                    relevance=_relevance_label(cand.score, abstained=True, is_cited=False),
                    cited=False,
                    channels=list(cand.channels),
                    file_type=rec.file_type,
                    tags=list(rec.tags),
                    page=rec.page_number,
                    snippet=clean_text_for_display(rec.text, max_chars=420),
                    full_text=clean_text_for_display(rec.parent_text or rec.text),
                )
            )
    else:
        # Append uncited top retrieved passages up to req.top_k so the UI source panel stays informative
        for cand in result.candidates:
            if len(citation_outs) >= req.top_k:
                break
            rec = cand.chunk
            if rec.chunk_id in seen_chunk_ids:
                continue
            seen_chunk_ids.add(rec.chunk_id)
            idx = len(citation_outs) + 1
            citation_outs.append(
                CitationOut(
                    index=idx,
                    chunk_id=rec.chunk_id,
                    source=rec.rel_path.rsplit("/", 1)[-1],
                    rel_path=rec.rel_path,
                    heading_path=rec.heading_path,
                    start_line=rec.start_line,
                    end_line=rec.end_line,
                    score=round(cand.score, 4),
                    relevance=_relevance_label(cand.score, abstained=False, is_cited=False),
                    cited=False,
                    channels=list(cand.channels),
                    file_type=rec.file_type,
                    tags=list(rec.tags),
                    page=rec.page_number,
                    snippet=clean_text_for_display(rec.text, max_chars=420),
                    full_text=clean_text_for_display(rec.parent_text or rec.text),
                )
            )

    ver = verify_citations(grounded.answer, num_sources=len(citation_outs))
    strength = "none" if grounded.abstained else grounded.evidence_level
    resolved_q = (
        result.plan.resolved_query
        if result.plan.resolved_query != result.plan.original_query
        else None
    )

    return QueryResponse(
        question=req.question,
        resolved_question=resolved_q,
        answer=grounded.answer,
        llm_backend=result.llm_backend,
        mode_used=grounded.mode_used,
        mode=req.mode,
        reranked=result.reranked,
        grounded=(not grounded.abstained and bool(cited_indices)),
        evidence_strength=strength,
        evidence_level=grounded.evidence_level,
        citation_precision=round(ver.citation_precision, 3),
        abstained=grounded.abstained,
        cited_indices=cited_indices,
        sentence_attribution=[round(float(s), 4) for s in grounded.sentence_attribution],
        sub_query_coverage=dict(grounded.sub_query_coverage),
        latency_ms=dict(grounded.latency_ms),
        retrieval_ms=result.retrieval_ms,
        generation_ms=result.generation_ms,
        total_ms=result.total_ms,
        citations=citation_outs,
        low_confidence_candidates=low_confidence_outs,
    )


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
        self.embedding_provider = embedding_provider
        self.embedding_model_id = embedding_model_id
        self.settings = settings
        self.store = SQLiteHybridIndexStore(
            index_dir,
            embedding_provider,
            rrf_k=settings.rrf_k,
            use_sparse=settings.use_sparse_embeddings,
        )
        self.pipeline = RagPipeline(store=self.store, settings=settings)
        self._suggestions_cache_key: tuple[str, int, str] | None = None
        self._suggestions_cache: list[dict[str, str]] = []
        self._ensure_loaded()

    def _ensure_loaded(self) -> None:
        if not self.store.exists():
            self.store.sync_detailed(self.kb_dir)

    def sync(self, *, force_rebuild: bool = False) -> IngestResponse:
        stats = self.store.sync_detailed(self.kb_dir, force_rebuild=force_rebuild)
        self._suggestions_cache_key = None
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
                SkippedFileOut(
                    rel_path=s.rel_path,
                    reason=sanitize_ingest_message(s.reason, self.kb_dir, self.kb_dir / s.rel_path),
                )
                for s in stats.skipped_files
            ],
            encoding_warnings=[
                EncodingWarningOut(
                    rel_path=w.rel_path,
                    warning=sanitize_ingest_message(w.warning, self.kb_dir, self.kb_dir / w.rel_path),
                )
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
    warmup: bool = False,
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
            model=cfg.embedding_model or None,
            output_dim=cfg.embedding_output_dim,
        )
    model_id = embedding_model_id or f"{cfg.embedding_provider}:{cfg.embedding_model or embedding_provider.dim}"

    state = AppState(
        kb_dir=resolved_kb,
        index_dir=resolved_index,
        embedding_provider=embedding_provider,
        embedding_model_id=model_id,
        settings=cfg,
    )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if warmup:
            state.pipeline.warmup()
        yield

    app = FastAPI(
        title="Rag-Second-Brain API",
        version="2.0.0",
        description="Local-first bilingual hybrid RAG over Markdown, PDF, and text notes.",
        lifespan=_lifespan,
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
            "chunks": len(state.store),
            "embedding_model": state.embedding_model_id,
            "kb_dir": str(state.kb_dir),
            "answer_mode": _default_answer_mode(state.settings),
            "ollama_model": state.settings.ollama_model or "",
        }

    @app.get("/api/stats")
    def stats() -> dict[str, object]:
        meta = state.store.get_meta()
        docs = state.store.list_documents()
        chunk_count = len(state.store)
        stale = state.store.check_staleness(state.kb_dir)
        all_tags = sorted({t for d in docs for t in d.tags})
        file_types = sorted({d.file_type for d in docs})
        skipped_files: list[dict[str, str]] = []
        raw_skipped = meta.get("skipped_files_json")
        if raw_skipped:
            try:
                skipped_files = [
                    {
                        "rel_path": item["rel_path"],
                        "reason": sanitize_ingest_message(
                            item["reason"], state.kb_dir, state.kb_dir / item["rel_path"]
                        ),
                    }
                    for item in json.loads(raw_skipped)
                ]
            except Exception:
                skipped_files = []
        encoding_warnings: list[dict[str, str]] = []
        raw_enc_warn = meta.get("encoding_warnings_json")
        if raw_enc_warn:
            try:
                encoding_warnings = [
                    {
                        "rel_path": item["rel_path"],
                        "warning": sanitize_ingest_message(
                            item["warning"], state.kb_dir, state.kb_dir / item["rel_path"]
                        ),
                    }
                    for item in json.loads(raw_enc_warn)
                ]
            except Exception:
                encoding_warnings = []
        unsupported_count = count_unsupported_files(state.kb_dir)
        is_empty = chunk_count == 0
        empty_reason = ""
        if is_empty:
            exts = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            if unsupported_count > 0:
                empty_reason = (
                    f"Found {unsupported_count} unsupported file(s), but no supported files ({exts}) "
                    f"in {state.kb_dir.name}."
                )
            else:
                empty_reason = f"No supported files ({exts}) were found in {state.kb_dir.name}."
        doc_rel_paths = {d.rel_path for d in docs}
        is_sample = _is_sample_corpus(state.kb_dir, doc_rel_paths)
        if is_sample:
            sample_questions = _SAMPLE_CORPUS_QUESTIONS
        else:
            cache_key = (str(state.kb_dir), chunk_count, meta.get("updated_at", ""))
            cache_key_str = "|".join([str(state.kb_dir), str(chunk_count), meta.get("updated_at", ""), state.embedding_model_id])
            if state._suggestions_cache_key != cache_key:
                cached = load_cached_suggestions(state.store.index_dir, cache_key_str)
                if cached is not None:
                    state._suggestions_cache = cached
                else:
                    state._suggestions_cache = generate_verified_store_suggestions(
                        state.pipeline,
                        state.store,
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
            "total_chunks": chunk_count,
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
            "meta": {
                k: (
                    json.dumps(encoding_warnings, ensure_ascii=False)
                    if k == "encoding_warnings_json"
                    else v
                )
                for k, v in meta.items()
                if k != "skipped_files_json"
            },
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

    def _empty_index_response(req: QueryRequest, t_start: float) -> QueryResponse:
        lang = ("zh" if _has_cjk(req.question) else "en") if req.language == "auto" else req.language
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
            mode_used="extractive",
            mode=req.mode,
            reranked=bool(req.enable_rerank),
            grounded=False,
            evidence_strength="none",
            evidence_level="abstain",
            citation_precision=1.0,
            abstained=True,
            cited_indices=[],
            retrieval_ms=0.0,
            generation_ms=0.0,
            total_ms=round((time.perf_counter() - t_start) * 1000.0, 2),
            citations=[],
        )

    def _validate_query_request(req: QueryRequest) -> None:
        """Apply the same request checks before synchronous or streaming execution."""
        pipeline = state.pipeline
        try:
            if len(state.store) > 0:
                try:
                    _, gen_mode = pipeline._resolve_backend(req.llm_backend)
                except LLMConfigurationError as exc:
                    raise HTTPException(
                        status_code=503,
                        detail=f"{exc} Switch LLM backend to 'local' for zero-key answers.",
                    ) from exc
                limit = pipeline._select_planner(gen_mode).config.max_query_chars
            else:
                limit = pipeline._select_planner("extractive").config.max_query_chars

            validate_query_text(req.question, limit)
            if req.query is not None and req.query.strip():
                validate_query_text(req.query, limit)
        except QueryInputError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/query", response_model=QueryResponse)
    def query(req: QueryRequest) -> QueryResponse:
        t_start = time.perf_counter()
        _validate_query_request(req)
        if len(state.store) == 0:
            return _empty_index_response(req, t_start)

        mode_lit: Literal["hybrid", "dense", "bm25"] = (
            req.mode if req.mode in {"hybrid", "dense", "bm25"} else "hybrid"  # type: ignore[assignment]
        )
        try:
            result = state.pipeline.query(
                req.question,
                history=req.history[-4:] if req.history else None,
                mode=mode_lit,
                top_k=req.top_k,
                enable_rerank=req.enable_rerank,
                llm_backend=req.llm_backend,
                filters=_build_filters(req),
                language=req.language,
                query_override=req.query,
            )
        except QueryInputError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (LLMConfigurationError, ValueError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"{exc} Switch LLM backend to 'local' for zero-key answers.",
            ) from exc
        except (LLMClientError, RuntimeError) as exc:
            raise HTTPException(
                status_code=502,
                detail=f"LLM backend ({req.llm_backend}) unavailable: {exc}",
            ) from exc
        return _pipeline_result_to_response(req, result)

    @app.post("/api/query/stream")
    def query_stream(req: QueryRequest) -> StreamingResponse:
        """Real SSE streaming endpoint emitting stage, meta, live delta tokens, and done events."""
        _validate_query_request(req)

        def _event_stream() -> Iterator[str]:
            t_start = time.perf_counter()
            if len(state.store) == 0:
                resp = _empty_index_response(req, t_start)
                yield f"event: meta\ndata: {json.dumps({'mode_used': resp.mode_used, 'llm_backend': resp.llm_backend, 'resolved_question': None, 'evidence_level': resp.evidence_level}, ensure_ascii=False)}\n\n"
                yield f"event: delta\ndata: {json.dumps({'text': resp.answer}, ensure_ascii=False)}\n\n"
                yield f"event: done\ndata: {resp.model_dump_json()}\n\n"
                return

            mode_lit: Literal["hybrid", "dense", "bm25"] = (
                req.mode if req.mode in {"hybrid", "dense", "bm25"} else "hybrid"  # type: ignore[assignment]
            )
            try:
                for ev in state.pipeline.query_stream(
                    req.question,
                    history=req.history[-4:] if req.history else None,
                    mode=mode_lit,
                    top_k=req.top_k,
                    enable_rerank=req.enable_rerank,
                    llm_backend=req.llm_backend,
                    filters=_build_filters(req),
                    language=req.language,
                    query_override=req.query,
                ):
                    if ev.type == "stage" and ev.payload is not None:
                        yield f"event: stage\ndata: {json.dumps(ev.payload, ensure_ascii=False)}\n\n"
                    elif ev.type == "meta" and ev.payload is not None:
                        yield f"event: meta\ndata: {json.dumps(ev.payload, ensure_ascii=False)}\n\n"
                    elif ev.type == "delta" and ev.payload is not None:
                        yield f"event: delta\ndata: {json.dumps(ev.payload, ensure_ascii=False)}\n\n"
                    elif ev.type == "final" and ev.result is not None:
                        resp = _pipeline_result_to_response(req, ev.result)
                        yield f"event: done\ndata: {resp.model_dump_json()}\n\n"
            except QueryInputError as exc:
                yield f"event: error\ndata: {json.dumps({'detail': str(exc), 'status_code': 400}, ensure_ascii=False)}\n\n"
            except (LLMConfigurationError, ValueError) as exc:
                yield f"event: error\ndata: {json.dumps({'detail': f'{exc} Switch LLM backend to local for zero-key answers.', 'status_code': 503}, ensure_ascii=False)}\n\n"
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

