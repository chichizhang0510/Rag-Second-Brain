import numpy as np

from src.embeddings.hash_provider import HashEmbeddingProvider


def test_hash_embeddings_are_deterministic_and_normalized() -> None:
    p = HashEmbeddingProvider(dim=32)
    a = p.embed(["topological sort"])
    b = p.embed(["topological sort"])
    assert np.allclose(a, b)
    assert abs(float(np.linalg.norm(a[0])) - 1.0) < 1e-6


def test_hash_provider_rejects_nonpositive_dim() -> None:
    try:
        HashEmbeddingProvider(dim=0)
        raised = False
    except ValueError:
        raised = True
    assert raised
