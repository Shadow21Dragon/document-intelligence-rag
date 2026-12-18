"""Data types for documents, chunks, citations and answers."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Chunk:
    chunk_id: str  # f"{doc_id}:{page}:{index_on_page}"
    doc_id: str
    page: int  # 1-based page number in the original PDF
    index_on_page: int
    text: str


@dataclass(frozen=True)
class Citation:
    chunk_id: str
    page: int
    score: float  # cosine similarity of the retrieved chunk
    snippet: str  # first ~240 chars of the chunk, for display

    def as_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "page": self.page,
            "score": round(self.score, 4),
            "snippet": self.snippet,
        }


@dataclass
class Answer:
    question: str
    answer_text: str
    citations: list[Citation] = field(default_factory=list)
    injection_warnings: list[str] = field(default_factory=list)
    session_id: str | None = None

    def as_dict(self) -> dict:
        return {
            "question": self.question,
            "answer": self.answer_text,
            "citations": [c.as_dict() for c in self.citations],
            "injection_warnings": self.injection_warnings,
            "session_id": self.session_id,
        }


class DocumentError(ValueError):
    """Base for user-facing document problems (mapped to HTTP 4xx in the API)."""


class MalformedPDFError(DocumentError):
    pass


class ScannedPDFError(DocumentError):
    """PDF has (almost) no extractable text — almost certainly scanned images.

    We fail loudly instead of indexing empty pages and hallucinating answers.
    OCR (e.g. Tesseract) is the documented next step; see README limitations.
    """


class EmptyDocumentError(DocumentError):
    pass
