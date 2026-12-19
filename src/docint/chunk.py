"""Page-aware word-window chunking (M1 step 2).

Ported from the preserved legacy ``document_rag.chunking.chunk_pages``.
Chunking never crosses page boundaries, so page citations built on these
chunks stay exact. Behaviour is locked by ``tests/test_parity_golden.py``
against ``tests/golden/legacy_golden.json`` (captured at commit 4528353),
including the legacy trailing-sliver rule: a final window no longer than
the overlap, already covered by the previous chunk on the same page, is
not emitted as its own chunk.

Note: ``doc_id`` is embedded verbatim in chunk IDs (as in legacy). Strict
document-ID validation happens at the ingest/store boundary (safety.py);
this pure function does not re-validate it.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Chunk:
    chunk_id: str  # f"{doc_id}:{page}:{index_on_page}"
    doc_id: str
    page: int  # 1-based page number in the original PDF
    index_on_page: int
    text: str


def chunk_pages(
    pages: list[str], doc_id: str, chunk_words: int = 250, overlap_words: int = 50
) -> list[Chunk]:
    if chunk_words <= 0:
        raise ValueError("chunk_words must be > 0")
    if not 0 <= overlap_words < chunk_words:
        raise ValueError("overlap_words must be in [0, chunk_words)")
    step = chunk_words - overlap_words
    chunks: list[Chunk] = []
    for page_no, page_text in enumerate(pages, start=1):
        words = page_text.split()
        if not words:
            continue
        for index_on_page, start in enumerate(range(0, len(words), step)):
            window = words[start : start + chunk_words]
            if not window:
                break
            # Skip a trailing sliver already covered by the previous chunk.
            if chunks and start > 0 and len(window) <= overlap_words and chunks[-1].page == page_no:
                break
            chunks.append(
                Chunk(
                    chunk_id=f"{doc_id}:{page_no}:{index_on_page}",
                    doc_id=doc_id,
                    page=page_no,
                    index_on_page=index_on_page,
                    text=" ".join(window),
                )
            )
            if start + chunk_words >= len(words):
                break
    return chunks
