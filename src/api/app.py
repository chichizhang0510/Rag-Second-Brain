"""FastAPI REST API + minimal web UI for Rag-Second-Brain."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from src.augment.builder import build_augmented
from src.augment.citations import verify_citations
from src.augment.types import AugmentOptions
from src.config.settings import RagSettings, get_settings
from src.embeddings.factory import create_embedding_provider
from src.embeddings.protocol import EmbeddingProvider
from src.index.corpus import ChunkIndex
from src.index.store import PersistentIndexStore
from src.llm_client.factory import create_llm_provider
from src.retrieve.pipeline import retrieve_from_index
from src.retrieve.types import RetrievalConfig, RetrievalFilter

_UI_HTML_PATH = Path(__file__).resolve().parent.parent / "ui" / "index.html"


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=1)
    query: str | None = None
    mode: str = Field(default="hybrid", pattern="^(bm25|dense|hybrid)$")
    top_k: int = Field(default=5, ge=1, le=20)
    enable_rerank: bool = False
    language: str = Field(default="en", pattern="^(en|zh)$")
    llm_backend: str = Field(default="auto", pattern="^(auto|local|ollama|openai)$")
    source_contains: str | None = None
    file_types: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    heading_contains: str | None = None


class CitationOut(BaseModel):
    index: int
    chunk_id: str
    source: str
    heading_path: str
    start_line: int
    end_line: int
    score: float
    channels: list[str]
    file_type: str
    tags: list[str]
    page: int | None
    snippet: str


class QueryResponse(BaseModel):
    question: str
    answer: str
    llm_backend: str
    mode: str
    reranked: bool
    grounded: bool
    citation_precision: float
    abstained: bool
    retrieval_ms: float
    generation_ms: float
    total_ms: float
    citations: list[CitationOut]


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
        )


def create_app(
    *,
    kb_dir: Path | None = None,
    index_dir: Path | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    embedding_model_id: str | None = None,
    settings: RagSettings | None = None,
) -> FastAPI:
    """Create the FastAPI application wired to a persistent incremental index."""
    cfg = settings or get_settings()
    resolved_kb = (kb_dir or cfg.kb_dir or (cfg.repo_root / "knowledge_base")).resolve()
    resolved_idx = (index_dir or cfg.index_dir or (cfg.repo_root / ".rag_index")).resolve()

    if embedding_provider is None:
        provider = create_embedding_provider(
            cfg.embedding_provider,
            model=cfg.embedding_model,
            dim=cfg.embedding_dim,
        )
        model_id = f"{cfg.embedding_provider}:{cfg.embedding_model}"
    else:
        provider = embedding_provider
        model_id = embedding_model_id or type(embedding_provider).__name__

    state = AppState(
        kb_dir=resolved_kb,
        index_dir=resolved_idx,
        embedding_provider=provider,
        embedding_model_id=model_id,
        settings=cfg,
    )

    app = FastAPI(
        title="Rag-Second-Brain",
        version="1.0.0",
        description="Local-first hybrid RAG Second Brain with ONNX embeddings, RRF fusion, cross-encoder reranking, and inline citations.",
    )
    app.state.rag = state

    @app.get("/", response_class=HTMLResponse)
    def ui_root() -> str:
        if _UI_HTML_PATH.is_file():
            return _UI_HTML_PATH.read_text(encoding="utf-8")
        return "<h1>Rag-Second-Brain</h1><p>UI file not found.</p>"

    @app.get("/api/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "chunks": len(state.index),
            "embedding_model": state.embedding_model_id,
        }

    @app.get("/api/stats")
    def stats() -> dict[str, object]:
        docs = state.store.list_documents()
        all_tags = sorted({t for d in docs for t in d.tags})
        file_types = sorted({d.file_type for d in docs})
        return {
            "kb_dir": str(state.kb_dir),
            "index_dir": str(state.store.index_dir),
            "embedding_model": state.embedding_model_id,
            "total_documents": len(docs),
            "total_chunks": len(state.index),
            "file_types": file_types,
            "tags": all_tags,
            "meta": state.store.get_meta(),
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

    @app.post("/api/ingest", response_model=IngestResponse)
    def ingest(req: IngestRequest) -> IngestResponse:
        if not state.kb_dir.is_dir():
            raise HTTPException(status_code=404, detail=f"Knowledge base not found: {state.kb_dir}")
        return state.sync(force_rebuild=req.force_rebuild)

    @app.post("/api/query", response_model=QueryResponse)
    def query(req: QueryRequest) -> QueryResponse:
        t_start = time.perf_counter()
        filt = RetrievalFilter(
            source_contains=req.source_contains or None,
            file_types=tuple(req.file_types),
            heading_contains=req.heading_contains or None,
            tags=tuple(req.tags),
        )
        rcfg = RetrievalConfig(
            top_k=req.top_k,
            mode=req.mode,
            fusion_k=max(req.top_k * 3, state.settings.fusion_k),
            rrf_k=state.settings.rrf_k,
            enable_rerank=req.enable_rerank,
            rerank_backend=state.settings.rerank_backend,
            rerank_model=state.settings.rerank_model,
            filter=None if filt.is_empty() else filt,
        )

        t_ret0 = time.perf_counter()
        hits = retrieve_from_index(
            req.query or req.question,
            state.index,
            rcfg,
            embedding_provider=state.embedding_provider,
        )
        retrieval_ms = (time.perf_counter() - t_ret0) * 1000.0

        messages, citations = build_augmented(
            hits,
            req.question,
            AugmentOptions(language=req.language),
        )

        t_gen0 = time.perf_counter()
        backend_name, llm = create_llm_provider(req.llm_backend, settings=state.settings)
        answer = llm.generate(messages)
        generation_ms = (time.perf_counter() - t_gen0) * 1000.0

        ver = verify_citations(answer, num_sources=len(citations))
        total_ms = (time.perf_counter() - t_start) * 1000.0

        citation_outs: list[CitationOut] = []
        for idx, (cit, hit) in enumerate(zip(citations, hits, strict=True), start=1):
            citation_outs.append(
                CitationOut(
                    index=idx,
                    chunk_id=cit.chunk_id,
                    source=cit.source,
                    heading_path=cit.heading_path,
                    start_line=cit.start_line,
                    end_line=cit.end_line,
                    score=round(hit.score, 4),
                    channels=list(hit.channels),
                    file_type=hit.file_type,
                    tags=list(hit.tags),
                    page=hit.page,
                    snippet=hit.text[:480],
                )
            )

        return QueryResponse(
            question=req.question,
            answer=answer,
            llm_backend=backend_name,
            mode=req.mode,
            reranked=req.enable_rerank,
            grounded=ver.grounded,
            citation_precision=round(ver.citation_precision, 3),
            abstained=ver.is_abstention,
            retrieval_ms=round(retrieval_ms, 2),
            generation_ms=round(generation_ms, 2),
            total_ms=round(total_ms, 2),
            citations=citation_outs,
        )

    return app
