"""Multi-document comparison over aligned BM25 retrieval (M2 step 2).

For each query, the same lexical search runs independently against
each document (exact page references preserved). Numeric facts
(amounts, percentages, durations, dates) are extracted from the
retrieved passages only and grouped across documents:

- ``differing_values`` — the same fact type has different values in
  different documents. This is a *candidate* disagreement, not a
  verdict: scope, dates and context may legitimately differ, and the
  calling agent must check before calling it a contradiction.
- ``shared_values`` — at least one identical fact value across docs.
- ``insufficient_evidence`` — at least one document has no
  *sufficiently relevant* passage for the query (see the sufficiency
  gate below). No contradiction is invented from absence: a missing
  fact in one document is reported as missing, never as disagreement
  about a specific value.

Sufficiency gate (M3 step 2, fixing real-world W3): a document counts
as retrieved for a query only when its top passage reaches the
evidence module's partial/strong band AND IDF-weighted coverage of at
least 0.34 (the existing weak/partial boundary — not a tuned value).
A single generic or stem-colliding term match (e.g. ``coding`` →
``code`` matching "ZIP code", coverage ≈0.25, evidence ``weak``) no
longer counts. Facts are likewise extracted only from passages at or
above the coverage threshold, so irrelevant passages cannot manufacture
differences. Gate details are reported per document in ``by_doc``;
nothing is silently discarded — insufficient documents stay visible
with their (weak) results attached.

BM25 here is lexical retrieval, not semantic search; paraphrases need
the same agent-supplied synonym queries as ``search``.
"""

from __future__ import annotations

import re

from .errors import DocintError, ErrorCode
from .safety import validate_doc_id
from .search import search_documents
from .store import Workspace

_AMOUNT_RE = re.compile(r"(?:USD|EUR|GBP|US\$|\$)\s*[\d][\d,]*(?:\.\d+)?", re.IGNORECASE)
_PERCENT_RE = re.compile(r"[\d][\d,]*(?:\.\d+)?\s*%")
_DURATION_RE = re.compile(r"\(?(\d[\d,]*)\)?\s*(days?|weeks?|months?|years?)\b", re.IGNORECASE)
_DATE_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}\s+(?:January|February|March|April|May|June|July|"
    r"August|September|October|November|December)\s+\d{4}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b",
    re.IGNORECASE,
)
_FACT_PATTERNS = (
    ("amount", _AMOUNT_RE),
    ("percent", _PERCENT_RE),
    ("duration", _DURATION_RE),
    ("date", _DATE_RE),
)


def _canonical(fact_type: str, raw: str) -> str:
    if fact_type == "amount":
        return re.sub(r"[\s,]+", "", raw).upper()
    if fact_type == "duration":
        match = _DURATION_RE.search(raw)
        if match:
            return f"{match.group(1).replace(',', '')} {match.group(2).lower().rstrip('s')}"
        return raw.lower()
    if fact_type == "percent":
        return re.sub(r"\s+", "", raw)
    return re.sub(r"\s+", " ", raw).strip().lower()


def extract_facts(text: str) -> list[dict]:
    """Extract typed numeric facts from passage text with display values."""
    facts: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for fact_type, pattern in _FACT_PATTERNS:
        for match in pattern.finditer(text):
            raw = match.group(0)
            # A duration already captured as part of an amount/date span is
            # still a duration fact; de-duplication is by (type, canonical).
            key = (fact_type, _canonical(fact_type, raw))
            if key in seen:
                continue
            seen.add(key)
            facts.append({"type": fact_type, "value": raw.strip(), "key": key[1]})
    return facts


def _facts_by_doc(passages_by_doc: dict[str, list[dict]]) -> tuple[list[dict], list[dict]]:
    """Group facts across documents into differences and agreements."""
    # type -> key -> {doc_id: {"values": [...], "pages": [...]}}
    grouped: dict[str, dict[str, dict[str, dict]]] = {}
    for doc_id, passages in passages_by_doc.items():
        for passage in passages:
            for fact in extract_facts(passage["text"]):
                per_key = grouped.setdefault(fact["type"], {}).setdefault(fact["key"], {})
                slot = per_key.setdefault(doc_id, {"values": [], "pages": []})
                if fact["value"] not in slot["values"]:
                    slot["values"].append(fact["value"])
                if passage["page"] not in slot["pages"]:
                    slot["pages"].append(passage["page"])

    differences: list[dict] = []
    agreements: list[dict] = []
    for fact_type, per_key in grouped.items():
        # A type-level difference exists when >=2 docs report the type and
        # their value sets are not identical.
        docs_with_type = set()
        for per_doc in per_key.values():
            docs_with_type.update(per_doc.keys())
        if len(docs_with_type) >= 2:
            keys_by_doc: dict[str, set[str]] = {}
            for key, per_doc in per_key.items():
                for doc_id in per_doc:
                    keys_by_doc.setdefault(doc_id, set()).add(key)
            value_sets = list(keys_by_doc.values())
            if any(s != value_sets[0] for s in value_sets[1:]):
                values_by_doc: dict[str, list[str]] = {}
                pages_by_doc: dict[str, list[int]] = {}
                for per_doc in per_key.values():
                    for doc_id, slot in per_doc.items():
                        for value in slot["values"]:
                            values_by_doc.setdefault(doc_id, [])
                            if value not in values_by_doc[doc_id]:
                                values_by_doc[doc_id].append(value)
                        pages_by_doc.setdefault(doc_id, [])
                        for page_no in slot["pages"]:
                            if page_no not in pages_by_doc[doc_id]:
                                pages_by_doc[doc_id].append(page_no)
                differences.append(
                    {
                        "type": fact_type,
                        "values_by_doc": values_by_doc,
                        "pages_by_doc": pages_by_doc,
                        "note": (
                            "Values differ across documents; this is a candidate "
                            "disagreement, not a proven contradiction -- check "
                            "scope and context before concluding."
                        ),
                    }
                )
        for key, per_doc in per_key.items():
            if len(per_doc) >= 2:
                first_value = next(iter(per_doc.values()))["values"][0]
                agreements.append(
                    {
                        "type": fact_type,
                        "value": first_value,
                        "key": key,
                        "doc_ids": sorted(per_doc.keys()),
                        "pages_by_doc": {doc_id: slot["pages"] for doc_id, slot in per_doc.items()},
                    }
                )
    differences.sort(key=lambda d: d["type"])
    agreements.sort(key=lambda a: (a["type"], a["key"]))
    return differences, agreements


# Mirrors the weak/partial boundary in evidence.assess_evidence.
_MIN_PASSAGE_COVERAGE = 0.34


def _doc_sufficiency(data: dict) -> dict:
    """Document-level evidence gate for one query's search result."""
    results = data["results"]
    level = data["evidence"]["level"]
    top = results[0] if results else None
    coverage = float(top["coverage"]) if top else 0.0
    sufficient = bool(top) and level in {"partial", "strong"} and coverage >= _MIN_PASSAGE_COVERAGE
    if top is None:
        reason = "no passages matched the query terms"
    elif sufficient:
        reason = f"top passage coverage {coverage:.0%} with {level} evidence"
    else:
        reason = (
            f"top passage has only {coverage:.0%} IDF-weighted coverage "
            f"({level} evidence); a weak lexical match is not sufficient"
        )
    return {
        "sufficient": sufficient,
        "top_coverage": round(coverage, 4),
        "top_matched_terms": list(top["matched_terms"]) if top else [],
        "evidence_level": level,
        "reason": reason,
    }


def compare_documents(
    workspace: Workspace,
    doc_ids: list[str],
    queries: list[str],
    *,
    top_k_per_doc: int = 3,
    collection: str | None = None,
) -> dict:
    """Align BM25 retrieval across >=2 documents for each query."""
    cleaned_ids: list[str] = []
    for doc_id in doc_ids or []:
        validated = validate_doc_id(doc_id)
        if validated not in cleaned_ids:
            cleaned_ids.append(validated)
    if len(cleaned_ids) < 2:
        raise DocintError(
            ErrorCode.INVALID_ARGUMENT, "compare requires at least two distinct documents."
        )
    if not queries:
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "compare requires at least one query.")
    documents = {doc_id: workspace.get_document(doc_id) for doc_id in cleaned_ids}

    aligned: list[dict] = []
    all_differences: list[dict] = []
    for query in queries:
        by_doc: dict[str, dict] = {}
        passages_by_doc: dict[str, list[dict]] = {}
        for doc_id in cleaned_ids:
            data = search_documents(
                workspace,
                [query],
                collection=collection,
                doc_ids=[doc_id],
                top_k=top_k_per_doc,
                per_doc_max=top_k_per_doc,
            )
            sufficiency = _doc_sufficiency(data)
            by_doc[doc_id] = {
                "doc_name": documents[doc_id]["name"],
                "evidence_level": data["evidence"]["level"],
                "unmatched_terms": data["unmatched_terms"],
                "sufficient": sufficiency["sufficient"],
                "sufficiency": sufficiency,
                "results": data["results"],
            }
            # Facts only from passages meeting the coverage threshold, so
            # irrelevant low-coverage passages cannot manufacture diffs.
            passages_by_doc[doc_id] = [
                r for r in data["results"] if float(r["coverage"]) >= _MIN_PASSAGE_COVERAGE
            ]
        differences, agreements = _facts_by_doc(passages_by_doc)
        for diff in differences:
            all_differences.append({"query": query, **diff})
        insufficient_docs = [doc_id for doc_id in cleaned_ids if not by_doc[doc_id]["sufficient"]]
        if insufficient_docs:
            status = "insufficient_evidence"
            status_reason = (
                "No sufficiently relevant passage retrieved from: "
                + ", ".join(documents[d]["name"] for d in insufficient_docs)
                + ". Weak or absent matches are reported as insufficient "
                "evidence, not disagreement."
            )
        elif differences:
            status = "differing_values"
            status_reason = (
                "Numeric values differ across documents (candidates for the "
                "agent to judge in context, not proven contradictions)."
            )
        elif agreements:
            status = "shared_values"
            status_reason = "Documents share at least one identical fact value."
        else:
            status = "retrieved_no_shared_facts"
            status_reason = "Passages retrieved from every document, but no comparable numeric facts were found."
        aligned.append(
            {
                "query": query,
                "status": status,
                "status_reason": status_reason,
                "by_doc": by_doc,
                "fact_differences": differences,
                "agreements": agreements,
            }
        )

    return {
        "untrusted_content": True,
        "attribution": (
            "Lexical BM25 retrieval aligned per document; fact differences are "
            "candidates for agent judgement, not verdicts."
        ),
        "doc_ids": cleaned_ids,
        "queries": list(queries),
        "aligned": aligned,
        "fact_differences": all_differences,
    }
