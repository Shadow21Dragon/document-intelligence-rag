"""RAG service: ingest PDFs into a per-document FAISS store, answer with
citations, keep per-session conversation history.

Storage layout (data_dir/<doc_id>/):
  chunks.json      chunk metadata + text (source of truth for citations)
  index.faiss      FAISS index (or absent if the NumPy fallback was used)
  vectors.npy      raw vectors (NumPy fallback / reload safety)
  embedder.pkl     fitted TF-IDF embedder state (local data only — never
                   load a pickle from an untrusted source)
"""

from __future__ import annotations

import json
import logging
import pickle
import uuid
from dataclasses import dataclass, field

from .chunking import chunk_pages
from .config import Settings
from .embeddings import Embedder, SentenceTransformerEmbedder, TfidfEmbedder
from .injection_guard import scan
from .llm import LLM, ExtractiveLLM, OpenAICompatibleLLM
from .models import Answer, Chunk, Citation, DocumentError
from .pdf_ingest import extract_pages
from .vector_index import FaissIndex, make_index

logger = logging.getLogger(__name__)


@dataclass
class DocumentStore:
    doc_id: str
    filename: str
    chunks: list[Chunk]
    index: object  # FaissIndex | NumpyIndex
    embedder: Embedder
    dim: int


@dataclass
class RagService:
    settings: Settings
    llm: LLM | None = None
    _docs: dict[str, DocumentStore] = field(default_factory=dict)
    _history: dict[str, list[dict]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.settings.validate()
        self.settings.data_path.mkdir(parents=True, exist_ok=True)
        if self.llm is None:
            self.llm = (
                OpenAICompatibleLLM(
                    self.settings.llm_api_key,
                    self.settings.llm_base_url,
                    self.settings.llm_model,
                    self.settings.llm_timeout_s,
                )
                if self.settings.llm_api_key
                else ExtractiveLLM()
            )
        logger.info(
            "RAG service ready (llm=%s, embeddings=%s)",
            self.llm.name,
            self.settings.embedding_backend,
        )

    # -- ingestion ----------------------------------------------------------
    def _new_embedder(self) -> Embedder:
        if self.settings.embedding_backend == "sentence-transformers":
            return SentenceTransformerEmbedder(self.settings.embedding_model)
        return TfidfEmbedder()

    def ingest(self, pdf_bytes: bytes, filename: str = "document.pdf") -> dict:
        if len(pdf_bytes) > self.settings.max_upload_bytes:
            raise DocumentError(
                f"File too large: {len(pdf_bytes)} bytes (limit {self.settings.max_upload_mb} MB)."
            )
        if not pdf_bytes:
            raise DocumentError("Uploaded file is empty.")
        pages = extract_pages(pdf_bytes, self.settings.min_page_chars)
        doc_id = uuid.uuid4().hex[:12]
        chunks = chunk_pages(
            pages, doc_id, self.settings.chunk_words, self.settings.chunk_overlap_words
        )
        if not chunks:
            raise DocumentError("No text chunks could be built from this PDF.")

        embedder = self._new_embedder()
        embedder.fit([c.text for c in chunks])
        vectors = embedder.embed([c.text for c in chunks])
        index = make_index(vectors.shape[1])
        index.add(vectors)

        warnings: list[str] = []
        for c in chunks:
            pats = scan(c.text)
            if pats:
                warnings.append(f"chunk {c.chunk_id} (page {c.page}): {', '.join(pats)}")

        store = DocumentStore(doc_id, filename, chunks, index, embedder, vectors.shape[1])
        self._docs[doc_id] = store
        self._persist(store)
        logger.info(
            "Ingested '%s' as %s: %d pages, %d chunks, %d injection warning(s)",
            filename,
            doc_id,
            len(pages),
            len(chunks),
            len(warnings),
        )
        return {
            "document_id": doc_id,
            "filename": filename,
            "pages": len(pages),
            "chunks": len(chunks),
            "injection_warnings": warnings,
        }

    def _persist(self, store: DocumentStore) -> None:
        d = self.settings.data_path / store.doc_id
        d.mkdir(parents=True, exist_ok=True)
        (d / "chunks.json").write_text(
            json.dumps(
                {
                    "filename": store.filename,
                    "dim": store.dim,
                    "chunks": [
                        {
                            "chunk_id": c.chunk_id,
                            "doc_id": c.doc_id,
                            "page": c.page,
                            "index_on_page": c.index_on_page,
                            "text": c.text,
                        }
                        for c in store.chunks
                    ],
                },
                indent=1,
            ),
            encoding="utf-8",
        )
        if isinstance(store.index, FaissIndex):
            store.index.save(str(d / "index.faiss"))
        with open(d / "embedder.pkl", "wb") as fh:
            pickle.dump(store.embedder, fh)

    def load_document(self, doc_id: str) -> DocumentStore:
        """Load a previously persisted document (survives restarts)."""
        if doc_id in self._docs:
            return self._docs[doc_id]
        d = self.settings.data_path / doc_id
        meta_path = d / "chunks.json"
        if not meta_path.exists():
            raise KeyError(f"Unknown document_id: {doc_id}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        chunks = [Chunk(**c) for c in meta["chunks"]]
        with open(d / "embedder.pkl", "rb") as fh:
            embedder = pickle.load(fh)  # local, self-generated file only
        vectors = embedder.embed([c.text for c in chunks])
        index = make_index(meta["dim"])
        index.add(vectors)
        store = DocumentStore(doc_id, meta["filename"], chunks, index, embedder, meta["dim"])
        self._docs[doc_id] = store
        return store

    def list_documents(self) -> list[str]:
        return sorted(self._docs)

    # -- question answering ---------------------------------------------------
    def ask(
        self, doc_id: str, question: str, session_id: str | None = None, top_k: int | None = None
    ) -> Answer:
        question = question.strip()
        if not question:
            raise DocumentError("Question must not be empty.")
        store = self.load_document(doc_id)
        k = min(top_k or self.settings.top_k, len(store.chunks))
        qvec = store.embedder.embed_query(question)
        idxs, scores = store.index.search(qvec, k)
        retrieved = [store.chunks[i] for i in idxs if 0 <= i < len(store.chunks)]
        scores = [float(s) for i, s in zip(idxs, scores) if 0 <= i < len(store.chunks)]

        warnings: list[str] = []
        for c in retrieved:
            for pat in scan(c.text):
                entry = f"page {c.page}: possible prompt injection ({pat})"
                if entry not in warnings:
                    warnings.append(entry)

        history = self._history.setdefault(session_id or "default", [])
        answer_text = self.llm.generate(question, retrieved, history)
        history.append({"role": "user", "content": question})
        history.append({"role": "assistant", "content": answer_text})
        del history[: max(0, len(history) - 2 * self.settings.history_max_turns)]

        citations = [
            Citation(c.chunk_id, c.page, s, c.text[:240]) for c, s in zip(retrieved, scores)
        ]
        return Answer(question, answer_text, citations, warnings, session_id or "default")

    def get_history(self, session_id: str) -> list[dict]:
        return list(self._history.get(session_id, []))

    def clear_history(self, session_id: str) -> None:
        self._history.pop(session_id, None)
