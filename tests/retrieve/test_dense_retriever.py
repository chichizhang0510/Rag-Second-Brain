from src.chunking.types import Chunk
from src.embeddings.hash_provider import HashEmbeddingProvider
from src.index.corpus import ChunkIndex
from src.retrieve.dense_retriever import DenseRetriever
from src.retrieve.types import RetrievalConfig


def test_dense_retriever_ranks_related_chunk_first() -> None:
    chunks = [
        Chunk("1", "a.md", "Sort", "a.md > Sort", "topological sorting DAG order", 1, 2),
        Chunk("2", "b.md", "Hash", "b.md > Hash", "hash table collision chaining", 1, 2),
    ]
    provider = HashEmbeddingProvider(dim=64)
    index = ChunkIndex(chunks=chunks)
    retriever = DenseRetriever(index, provider, RetrievalConfig(top_k=2, min_score=-1.0))
    hits = retriever.retrieve("topological sorting")
    assert hits
    assert hits[0].chunk_id == "1"
    assert hits[0].channels == ("dense",)
