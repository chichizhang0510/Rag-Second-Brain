"""Tests for LocalExtractiveLLM, citation verification, and LLM factory."""

from __future__ import annotations

from src.augment.builder import build_augmented
from src.augment.citations import verify_citations
from src.augment.types import AugmentOptions
from src.config.settings import RagSettings
from src.llm_client.factory import create_llm_provider
from src.llm_client.local_extractive import LocalExtractiveLLM
from src.retrieve.types import RetrievalHit


def test_local_extractive_cites_and_abstains() -> None:
    hit = RetrievalHit(
        chunk_id="raft-1",
        source="02_distributed_systems.md",
        heading="Raft Consensus",
        heading_path="02_distributed_systems.md > Raft Consensus",
        text="Raft elects a leader via majority quorum votes and replicates logs with AppendEntries RPCs.",
        score=0.9,
        start_line=1,
        end_line=5,
    )
    llm = LocalExtractiveLLM()

    msgs, cits = build_augmented([hit], "How does Raft elect a leader and replicate logs?", AugmentOptions(language="en"))
    ans = llm.generate(msgs)
    ver = verify_citations(ans, num_sources=len(cits))
    assert ver.grounded
    assert not ver.is_abstention
    assert 1 in ver.cited_indices

    # Unrelated question -> explicit abstention
    msgs2, cits2 = build_augmented([hit], "What oven temperature bakes sourdough brioche?", AugmentOptions(language="en"))
    ans2 = llm.generate(msgs2)
    ver2 = verify_citations(ans2, num_sources=len(cits2))
    assert ver2.is_abstention
    assert ver2.grounded


def test_llm_factory_auto_falls_back_to_local() -> None:
    name, provider = create_llm_provider("auto", settings=RagSettings(openai_api_key="", ollama_model=""))
    assert name == "local"
    assert isinstance(provider, LocalExtractiveLLM)
