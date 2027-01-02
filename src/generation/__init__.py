"""Track E: Citation-grounded generation with CRAG routing and sentence attribution guard."""

from src.generation.attribution import AttributionResult, SentenceAttributionGuard, SentenceCheck
from src.generation.config import (
    DEFAULT_OLLAMA_MODEL,
    SUPPORTED_OLLAMA_MODELS,
    GenerationConfig,
)
from src.generation.constraints import (
    ConstraintCheckResult,
    ConstraintConflict,
    ConstraintConflictChecker,
)
from src.generation.crag import CRAGDecision, CRAGRoute, CRAGRouter
from src.generation.extractive import EnhancedExtractiveGenerator
from src.generation.generator import AnswerGenerator, StreamChunk
from src.generation.prompts import build_grounded_messages
from src.generation.protocols import (
    EvidencePassage,
    LexicalFallbackReranker,
    NormalizedPassage,
    RerankerProtocol,
    RetrievedCandidate,
    ScorePairsRerankerAdapter,
    normalize_candidate,
    resolve_reranker,
)

__all__ = [
    "AnswerGenerator",
    "AttributionResult",
    "CRAGDecision",
    "CRAGRoute",
    "CRAGRouter",
    "ConstraintCheckResult",
    "ConstraintConflict",
    "ConstraintConflictChecker",
    "DEFAULT_OLLAMA_MODEL",
    "EnhancedExtractiveGenerator",
    "EvidencePassage",
    "GenerationConfig",
    "LexicalFallbackReranker",
    "NormalizedPassage",
    "RerankerProtocol",
    "RetrievedCandidate",
    "SUPPORTED_OLLAMA_MODELS",
    "ScorePairsRerankerAdapter",
    "SentenceAttributionGuard",
    "SentenceCheck",
    "StreamChunk",
    "build_grounded_messages",
    "normalize_candidate",
    "resolve_reranker",
]
