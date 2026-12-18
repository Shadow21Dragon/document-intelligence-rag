"""Embedding backends behind one protocol.

- `TfidfEmbedder` (default): scikit-learn TF-IDF fitted per document, L2
  normalised. Runs offline, zero cost, deterministic — ideal for tests and
  for demonstrating the whole RAG pipeline. Weakness: no synonym/semantic
  matching ("buy" != "purchase") and vocabulary is per-document.
- `SentenceTransformerEmbedder`: dense semantic embeddings
  (all-MiniLM-L6-v2 by default). Needs the optional `embeddings` extra
  (pulls in torch). Use it when semantic recall matters.

Both produce L2-normalised vectors so cosine similarity = dot product,
which is what the FAISS IndexFlatIP below exploits.
"""

from __future__ import annotations

import logging
from typing import Protocol

import numpy as np

logger = logging.getLogger(__name__)


def _normalise(x: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (x / norms).astype(np.float32)


class Embedder(Protocol):
    def fit(self, texts: list[str]) -> None: ...
    def embed(self, texts: list[str]) -> np.ndarray: ...
    def embed_query(self, text: str) -> np.ndarray: ...


class TfidfEmbedder:
    def __init__(self, max_features: int = 50_000, ngram_max: int = 2) -> None:
        self._max_features = max_features
        self._ngram_max = ngram_max
        self._vectorizer = None

    def fit(self, texts: list[str]) -> None:
        from sklearn.feature_extraction.text import TfidfVectorizer

        self._vectorizer = TfidfVectorizer(
            max_features=self._max_features, ngram_range=(1, self._ngram_max), sublinear_tf=True
        )
        self._vectorizer.fit(texts)

    def embed(self, texts: list[str]) -> np.ndarray:
        if self._vectorizer is None:
            raise RuntimeError("TfidfEmbedder.fit() must be called first")
        return _normalise(self._vectorizer.transform(texts).toarray())

    def embed_query(self, text: str) -> np.ndarray:
        return self.embed([text])[0]

    # Pickling support for the per-document store (local data dir only).
    def __getstate__(self):
        return {"vectorizer": self._vectorizer}

    def __setstate__(self, state):
        self._vectorizer = state["vectorizer"]


class SentenceTransformerEmbedder:
    def __init__(self, model_name: str = "sentence-transformers/all-MiniLM-L6-v2") -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise ImportError(
                "sentence-transformers is not installed. Install with: "
                "pip install -e '.[embeddings]' (pulls in torch), "
                "or set EMBEDDING_BACKEND=tfidf."
            ) from exc
        self._model = SentenceTransformer(model_name)
        self.model_name = model_name
        logger.info("Loaded sentence-transformer '%s'", model_name)

    def fit(self, texts: list[str]) -> None:
        return None  # pretrained model: nothing to fit

    def embed(self, texts: list[str]) -> np.ndarray:
        return _normalise(np.asarray(self._model.encode(texts, show_progress_bar=False)))

    def embed_query(self, text: str) -> np.ndarray:
        return self.embed([text])[0]
