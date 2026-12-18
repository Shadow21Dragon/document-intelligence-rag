"""Retrieval evaluation on a labelled QA set.

Metrics (standard IR definitions, implemented directly — no library magic):
- Recall@k: fraction of relevant pages found among the top-k retrieved chunks.
- Precision@k: fraction of the top-k retrieved chunks that are relevant.
- MRR: mean reciprocal rank of the first relevant chunk.
- Faithfulness proxy: fraction of answer content-words that appear in the
  retrieved context. This is a cheap lexical sanity check, NOT an LLM judge —
  it is labelled as such everywhere it is reported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_WORD = re.compile(r"[a-z0-9][a-z0-9\-']+")


def recall_at_k(retrieved_pages: list[int], relevant_pages: set[int], k: int) -> float:
    if not relevant_pages:
        return 0.0
    hits = len(set(retrieved_pages[:k]) & relevant_pages)
    return hits / len(relevant_pages)


def precision_at_k(retrieved_pages: list[int], relevant_pages: set[int], k: int) -> float:
    if k <= 0:
        return 0.0
    hits = sum(1 for p in retrieved_pages[:k] if p in relevant_pages)
    return hits / k


def reciprocal_rank(retrieved_pages: list[int], relevant_pages: set[int]) -> float:
    for i, page in enumerate(retrieved_pages, start=1):
        if page in relevant_pages:
            return 1.0 / i
    return 0.0


def faithfulness_proxy(answer: str, context_texts: list[str]) -> float:
    """Share of answer content words present in the retrieved context (0..1)."""
    answer_words = {w for w in _WORD.findall(answer.lower()) if len(w) > 2}
    if not answer_words:
        return 1.0
    context_words = set()
    for text in context_texts:
        context_words.update(_WORD.findall(text.lower()))
    return len(answer_words & context_words) / len(answer_words)


@dataclass
class EvalReport:
    n_questions: int
    recall_at_k: float
    precision_at_k: float
    mrr: float
    faithfulness_proxy: float
    k: int

    def as_dict(self) -> dict:
        return {
            "n_questions": self.n_questions,
            "k": self.k,
            "recall_at_k": round(self.recall_at_k, 4),
            "precision_at_k": round(self.precision_at_k, 4),
            "mrr": round(self.mrr, 4),
            "faithfulness_proxy": round(self.faithfulness_proxy, 4),
        }


def evaluate(service, doc_id: str, qa_items: list[dict], k: int = 5) -> EvalReport:
    """qa_items: [{"question": str, "relevant_pages": [int, ...]}, ...]"""
    if not qa_items:
        raise ValueError("qa_items must not be empty")
    recalls, precisions, rrs, faiths = [], [], [], []
    store = service.load_document(doc_id)
    by_id = {c.chunk_id: c for c in store.chunks}
    for item in qa_items:
        relevant = set(item["relevant_pages"])
        ans = service.ask(doc_id, item["question"], session_id="__eval__", top_k=k)
        pages = [c.page for c in ans.citations]
        recalls.append(recall_at_k(pages, relevant, k))
        precisions.append(precision_at_k(pages, relevant, k))
        rrs.append(reciprocal_rank(pages, relevant))
        faiths.append(
            faithfulness_proxy(ans.answer_text, [by_id[c.chunk_id].text for c in ans.citations])
        )
    service.clear_history("__eval__")
    n = len(qa_items)
    return EvalReport(n, sum(recalls) / n, sum(precisions) / n, sum(rrs) / n, sum(faiths) / n, k)
