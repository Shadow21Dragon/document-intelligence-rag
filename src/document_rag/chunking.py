"""Word-window chunking per page, with configurable overlap.

Chunking per page (never across page boundaries) keeps page citations exact.
Overlap trades index size for recall: a sentence split across a boundary
still appears whole in at least one chunk.
"""

from __future__ import annotations

from .models import Chunk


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
        for start in range(0, len(words), step):
            window = words[start : start + chunk_words]
            if not window:
                break
            # Skip a trailing sliver already covered by the previous chunk.
            if chunks and start > 0 and len(window) <= overlap_words and chunks[-1].page == page_no:
                break
            chunk_idx = sum(1 for c in chunks if c.page == page_no)
            chunks.append(
                Chunk(
                    chunk_id=f"{doc_id}:{page_no}:{chunk_idx}",
                    doc_id=doc_id,
                    page=page_no,
                    index_on_page=chunk_idx,
                    text=" ".join(window),
                )
            )
            if start + chunk_words >= len(words):
                break
    return chunks
