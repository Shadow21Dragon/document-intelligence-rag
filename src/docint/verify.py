"""Strict verbatim citation verification (M2 step 2).

A claim ``{"doc": <id-or-name>, "page": N, "quote": "..."}`` is verified
only when the quote occurs on the cited page of the cited document:

- ``exact`` — byte-for-byte substring of the stored page text;
- ``normalized`` — substring after NFKC/whitespace/punctuation
  normalisation (reported distinctly, never silently merged);
- ``wrong_page`` — found on a different page of the same document
  (fails; ``correct_page`` is reported);
- ``partial_match`` — not a substring anywhere, but ≥80% of the quote's
  tokens occur on the cited page (altered quotation; fails);
- ``not_found`` — fabricated or from another document (fails);
- ``unknown_doc`` / ``invalid_claim`` — cannot be checked (fails).

Only ``exact`` and ``normalized`` count as verified. Partial or altered
quotations never silently pass.
"""

from __future__ import annotations

import re
import unicodedata

from .errors import DocintError, ErrorCode
from .safety import validate_doc_id
from .store import Workspace

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_PARTIAL_THRESHOLD = 0.80
_QUOTE_TRANSLATION = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "–": "-",
        "—": "-",
        "…": "...",
    }
)


def normalise_text(text: str) -> str:
    """NFKC + quote/dash folding + whitespace collapse (for comparison)."""
    text = unicodedata.normalize("NFKC", text).translate(_QUOTE_TRANSLATION)
    return re.sub(r"\s+", " ", text).strip()


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(unicodedata.normalize("NFKC", text).lower()))


def _resolve_doc(workspace: Workspace, doc_ref: object):
    """Return the document dict for an ID or exact filename, else None."""
    if not isinstance(doc_ref, str) or not doc_ref.strip():
        return None
    try:
        validate_doc_id(doc_ref)
    except DocintError:
        pass  # not ID-shaped: treat as a document name below
    else:
        try:
            return workspace.get_document(doc_ref)
        except DocintError:
            return None
    for doc in workspace.list_documents():
        if doc["name"] == doc_ref:
            return doc
    return None


def _find_pages(pages: list[dict], quote: str, *, normalised: bool):
    """Page numbers whose text contains ``quote`` (exact or normalised)."""
    found = []
    needle = normalise_text(quote) if normalised else quote
    if not needle:
        return found
    for entry in pages:
        haystack = normalise_text(entry["text"]) if normalised else entry["text"]
        if needle in haystack:
            found.append(entry["page"])
    return found


def verify_claim(workspace: Workspace, claim: object, index: int) -> dict:
    base = {"index": index, "doc_id": None, "doc_name": None, "page": None}
    if not isinstance(claim, dict):
        return {
            **base,
            "status": "invalid_claim",
            "verified": False,
            "reason": "claim is not an object",
        }
    doc_ref, page, quote = claim.get("doc"), claim.get("page"), claim.get("quote")
    if isinstance(page, int) and not isinstance(page, bool) and page >= 1:
        base["page"] = page
    if not isinstance(quote, str) or not quote.strip():
        return {
            **base,
            "status": "invalid_claim",
            "verified": False,
            "reason": "quote must be a non-empty string",
        }
    if base["page"] is None:
        return {
            **base,
            "status": "invalid_claim",
            "verified": False,
            "reason": "page must be a positive integer",
        }

    document = _resolve_doc(workspace, doc_ref)
    if document is None:
        return {
            **base,
            "status": "unknown_doc",
            "verified": False,
            "reason": "document not found in this workspace",
        }
    base.update({"doc_id": document["doc_id"], "doc_name": document["name"]})
    pages = workspace.get_pages(document["doc_id"])
    by_page = {entry["page"]: entry["text"] for entry in pages}
    cited_text = by_page.get(base["page"])

    if cited_text is not None and quote in cited_text:
        return {**base, "status": "exact", "verified": True, "match_kind": "exact"}

    normalised_quote = normalise_text(quote)
    if (
        cited_text is not None
        and normalised_quote
        and normalised_quote in normalise_text(cited_text)
    ):
        return {**base, "status": "normalized", "verified": True, "match_kind": "normalized"}

    for normalised_flag, kind in ((False, "exact"), (True, "normalized")):
        found = [
            p for p in _find_pages(pages, quote, normalised=normalised_flag) if p != base["page"]
        ]
        if found:
            return {
                **base,
                "status": "wrong_page",
                "verified": False,
                "match_kind": kind,
                "correct_page": min(found),
                "reason": "quote found on a different page than cited",
            }

    quote_tokens = _tokens(quote)
    if quote_tokens and cited_text is not None:
        containment = len(quote_tokens & _tokens(cited_text)) / len(quote_tokens)
        if containment >= _PARTIAL_THRESHOLD:
            return {
                **base,
                "status": "partial_match",
                "verified": False,
                "match_kind": None,
                "token_containment": round(containment, 4),
                "reason": "quote is altered or partial relative to the cited page",
            }

    return {
        **base,
        "status": "not_found",
        "verified": False,
        "match_kind": None,
        "reason": "quote not found in the cited document",
    }


def verify_citations(workspace: Workspace, claims: object) -> dict:
    """Verify a list of claims; return per-claim results plus a summary."""
    if not isinstance(claims, list) or not claims:
        raise DocintError(
            ErrorCode.INVALID_ARGUMENT, "claims must be a non-empty JSON array of objects."
        )
    results = [verify_claim(workspace, claim, i) for i, claim in enumerate(claims)]
    counts: dict[str, int] = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    verified = sum(1 for r in results if r["verified"])
    return {
        "results": results,
        "summary": {
            "total": len(results),
            "verified": verified,
            "unverified": len(results) - verified,
            "by_status": counts,
            "all_verified": verified == len(results),
        },
    }
