"""Shared-collection BM25 lexical search and passage retrieval (M2).

Retrieval is **lexical, not semantic**: SQLite FTS5 ranks chunks with
BM25 over porter-stemmed terms, so paraphrases with no shared
vocabulary will miss unless the calling agent also supplies synonym
queries (multi-query reciprocal-rank fusion supports exactly that).
Scores are comparable across documents because one shared index and
one IDF space cover the whole collection.

Determinism: per-query candidates are ordered by ``bm25, chunk id``;
fused results sort by ``(-rrf_score, doc_id, page, chunk_index)`` —
identical inputs always produce identical ordering.
"""

from __future__ import annotations

import math
import re
import unicodedata

from .errors import DocintError, ErrorCode
from .evidence import assess_evidence, scan_text
from .safety import validate_collection, validate_doc_id
from .store import Workspace

_STOPWORDS = {
    "a",
    "an",
    "the",
    "is",
    "are",
    "was",
    "were",
    "what",
    "which",
    "when",
    "where",
    "why",
    "who",
    "whom",
    "how",
    "long",
    "many",
    "much",
    "far",
    "do",
    "does",
    "did",
    "in",
    "on",
    "at",
    "of",
    "for",
    "to",
    "and",
    "or",
    "it",
    "its",
    "this",
    "that",
    "be",
    "by",
    "with",
    "as",
    "from",
    "can",
    "will",
    "should",
    "there",
    "their",
}
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_RRF_K = 60


def content_terms(query: str) -> list[str]:
    """Normalised content terms of a query: NFKC, lowercased, stopwords
    and 1-character tokens dropped, order preserved, de-duplicated."""
    normalised = unicodedata.normalize("NFKC", query).lower()
    terms: list[str] = []
    for token in _TOKEN_RE.findall(normalised):
        if len(token) < 2 or token in _STOPWORDS or token in terms:
            continue
        terms.append(token)
    return terms


def _fts_or_query(terms: list[str]) -> str:
    return " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)


def _idf(df: int, total_chunks: int) -> float:
    return math.log(1.0 + (total_chunks - df + 0.5) / (df + 0.5))


def search_documents(
    workspace: Workspace,
    queries: list[str],
    *,
    collection: str | None = "default",
    doc_ids: list[str] | None = None,
    top_k: int = 8,
    per_doc_max: int = 3,
    max_chars: int = 2000,
) -> dict:
    """BM25 search over the shared index with multi-query RRF fusion.

    Returns the ``data`` payload for the ``search`` CLI command,
    including the advisory evidence block. Raises ``INVALID_ARGUMENT``
    for empty/stopword-only queries or malformed document IDs.
    """
    if collection is not None:
        validate_collection(collection)
    if doc_ids:
        doc_ids = [validate_doc_id(doc_id) for doc_id in doc_ids]
    if top_k < 1:
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "top_k must be >= 1.")
    if per_doc_max < 1:
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "per_doc_max must be >= 1.")

    query_terms: list[list[str]] = []
    all_terms: list[str] = []
    for query in queries:
        if not isinstance(query, str):
            raise DocintError(ErrorCode.INVALID_ARGUMENT, "Each query must be a string.")
        terms = content_terms(query)
        if not terms:
            raise DocintError(
                ErrorCode.INVALID_ARGUMENT,
                "Query has no content terms (empty, or stop-words only).",
                hint="Pass keyword queries, e.g. --query 'terminate written notice'.",
            )
        query_terms.append(terms)
        for term in terms:
            if term not in all_terms:
                all_terms.append(term)

    total_chunks = workspace.chunk_total(collection, doc_ids)
    dfs = {term: workspace.term_df(term, collection, doc_ids) for term in all_terms}
    unmatched_terms = [term for term in all_terms if dfs[term] == 0]
    idfs = {term: _idf(dfs[term], total_chunks) for term in all_terms}
    idf_total = sum(idfs.values())

    candidate_pool = max(top_k * 6, 20)
    fused: dict[int, dict] = {}
    for terms in query_terms:
        rows = workspace.search_fts(
            _fts_or_query(terms), candidate_pool, collection=collection, doc_ids=doc_ids
        )
        for rank, row in enumerate(rows, start=1):
            entry = fused.setdefault(
                row["rowid"],
                {"row": row, "rrf": 0.0, "bm25_best": row["score"]},
            )
            entry["rrf"] += 1.0 / (_RRF_K + rank)
            entry["bm25_best"] = min(entry["bm25_best"], row["score"])

    ordered = sorted(
        fused.values(),
        key=lambda e: (
            -e["rrf"],
            e["row"]["doc_id"],
            e["row"]["page"],
            e["row"]["chunk_index"],
            e["row"]["rowid"],
        ),
    )

    results: list[dict] = []
    per_doc_counts: dict[str, int] = {}
    for entry in ordered:
        if len(results) >= top_k:
            break
        row = entry["row"]
        if per_doc_counts.get(row["doc_id"], 0) >= per_doc_max:
            continue
        per_doc_counts[row["doc_id"]] = per_doc_counts.get(row["doc_id"], 0) + 1
        matched = [
            t for t in all_terms if dfs[t] > 0 and workspace.chunk_matches_term(row["rowid"], t)
        ]
        coverage = (sum(idfs[t] for t in matched) / idf_total) if idf_total > 0 else 0.0
        text = row["text"]
        truncated = len(text) > max_chars
        results.append(
            {
                "rank": len(results) + 1,
                "doc_id": row["doc_id"],
                "doc_name": row["doc_name"],
                "page": row["page"],
                "page_label": row["page_label"],
                "chunk_id": row["chunk_id"],
                "score": round(entry["rrf"], 6),
                "bm25": round(float(entry["bm25_best"]), 4),
                "coverage": round(coverage, 4),
                "matched_terms": matched,
                "text": text[:max_chars] if truncated else text,
                "text_truncated": truncated,
                "flags": scan_text(text),
            }
        )

    return {
        "untrusted_content": True,
        "collection": collection,
        "queries": list(queries),
        "unmatched_terms": unmatched_terms,
        "evidence": assess_evidence(results, unmatched_terms),
        "results": results,
    }


def parse_page_spec(spec: str) -> list[int]:
    """Parse ``1-3,5,9-10`` into a de-duplicated page list (order kept)."""
    if not isinstance(spec, str) or not spec.strip():
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "Page spec must not be empty.")
    pages: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise DocintError(ErrorCode.INVALID_ARGUMENT, f"Invalid page spec: {spec!r}")
        if "-" in part:
            bounds = part.split("-", 1)
            try:
                start, end = int(bounds[0]), int(bounds[1])
            except ValueError:
                raise DocintError(
                    ErrorCode.INVALID_ARGUMENT, f"Invalid page range: {part!r}"
                ) from None
            if start < 1 or end < start:
                raise DocintError(ErrorCode.INVALID_ARGUMENT, f"Invalid page range: {part!r}")
            span = list(range(start, end + 1))
        else:
            try:
                single = int(part)
            except ValueError:
                raise DocintError(ErrorCode.INVALID_ARGUMENT, f"Invalid page: {part!r}") from None
            if single < 1:
                raise DocintError(ErrorCode.INVALID_ARGUMENT, f"Invalid page: {part!r}")
            span = [single]
        for page_no in span:
            if page_no not in pages:
                pages.append(page_no)
    if len(pages) > 50:
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "Page spec selects more than 50 pages.")
    return pages


def get_passage(
    workspace: Workspace,
    doc_id: str,
    page_numbers: list[int],
    *,
    max_chars: int = 12000,
) -> dict:
    """Return exact stored page text for ``doc_id`` at ``page_numbers``."""
    validate_doc_id(doc_id)
    document = workspace.get_document(doc_id)
    by_page = {entry["page"]: entry for entry in workspace.get_pages(doc_id)}
    pages: list[dict] = []
    missing: list[int] = []
    for page_no in page_numbers:
        entry = by_page.get(page_no)
        if entry is None:
            missing.append(page_no)
            continue
        text = entry["text"]
        truncated = len(text) > max_chars
        pages.append(
            {
                "page": page_no,
                "page_label": entry["page_label"],
                "text": text[:max_chars] if truncated else text,
                "text_truncated": truncated,
            }
        )
    return {
        "doc_id": doc_id,
        "doc_name": document["name"],
        "pages": pages,
        "missing_pages": missing,
    }
