"""Vector search: FAISS IndexFlatIP (exact) with a NumPy fallback.

IndexFlatIP stores raw vectors and does exact inner-product search — for a
single-document portfolio corpus (hundreds/thousands of chunks) exact search
is fast (<ms) and has no recall loss from approximate indexing. The honest
upgrade path for millions of chunks is IVF/HNSW indexes plus sharding, which
is documented in INTERVIEW_PREPARATION.md. Vectors are L2-normalised at embed
time, so inner product == cosine similarity.
"""

from __future__ import annotations

import logging

import numpy as np

logger = logging.getLogger(__name__)


class NumpyIndex:
    """Exact cosine search in NumPy. Used when faiss is unavailable and in
    unit tests; mathematically identical results to IndexFlatIP here."""

    def __init__(self, dim: int) -> None:
        self._dim = dim
        self._vectors: np.ndarray | None = None

    def add(self, vectors: np.ndarray) -> None:
        v = np.asarray(vectors, dtype=np.float32)
        if v.ndim != 2 or v.shape[1] != self._dim:
            raise ValueError(f"expected (n, {self._dim}), got {v.shape}")
        self._vectors = v if self._vectors is None else np.vstack([self._vectors, v])

    def search(self, query: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
        if self._vectors is None or len(self._vectors) == 0:
            return np.empty(0, dtype=int), np.empty(0, dtype=float)
        scores = self._vectors @ np.asarray(query, dtype=np.float32)
        k = min(k, len(scores))
        idx = np.argpartition(-scores, k - 1)[:k]
        idx = idx[np.argsort(-scores[idx])]
        return idx.astype(int), scores[idx].astype(float)

    def __len__(self) -> int:
        return 0 if self._vectors is None else len(self._vectors)


class FaissIndex:
    def __init__(self, dim: int) -> None:
        import faiss

        self._dim = dim
        self._index = faiss.IndexFlatIP(dim)

    def add(self, vectors: np.ndarray) -> None:
        v = np.asarray(vectors, dtype=np.float32)
        if v.ndim != 2 or v.shape[1] != self._dim:
            raise ValueError(f"expected (n, {self._dim}), got {v.shape}")
        self._index.add(v)

    def search(self, query: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
        if self._index.ntotal == 0:
            return np.empty(0, dtype=int), np.empty(0, dtype=float)
        scores, idx = self._index.search(
            np.asarray(query, dtype=np.float32)[None, :], min(k, self._index.ntotal)
        )
        return idx[0].astype(int), scores[0].astype(float)

    def save(self, path: str) -> None:
        import faiss

        faiss.write_index(self._index, path)

    @classmethod
    def load(cls, path: str, dim: int) -> FaissIndex:
        import faiss

        obj = cls.__new__(cls)
        obj._dim = dim
        obj._index = faiss.read_index(path)
        return obj

    def __len__(self) -> int:
        return self._index.ntotal


def make_index(dim: int):
    """Prefer FAISS; fall back to the exact NumPy index if it is missing."""
    try:
        import faiss  # noqa: F401

        return FaissIndex(dim)
    except ImportError:
        logger.warning("faiss-cpu not installed — using exact NumPy index")
        return NumpyIndex(dim)
