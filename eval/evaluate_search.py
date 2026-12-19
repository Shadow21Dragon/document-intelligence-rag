"""BM25 lexical-search evaluation (M2 step 1).

Builds a small deterministic corpus with ``docint.doctor.sample_pdf_bytes``
(no binary fixtures, no reportlab), ingests it into a temporary workspace,
and scores ``search_documents`` against ``eval/qa.jsonl``:

- Recall@k / Precision@k / MRR over answerable items (legacy definitions:
  precision divides by ``k`` even when fewer than ``k`` chunks match);
- the same broken down by kind, including ``paraphrase_unexpanded`` —
  lexical BM25 with no shared vocabulary must fail there, and the report
  says so instead of hiding it;
- abstention on negative items: correct when evidence is ``none``/``weak``.

Usage: ``python eval/evaluate_search.py [--qa PATH] [--k 5]``
Prints one JSON report to stdout.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from docint.doctor import sample_pdf_bytes
from docint.ingest import ingest_paths
from docint.safety import Limits
from docint.search import search_documents
from docint.store import Workspace

CORPUS: dict[str, list[str]] = {
    "contract-a.pdf": [
        (
            "SERVICE AGREEMENT. The supplier shall deliver goods within thirty (30) days "
            "of order. Payment terms are net 45 days from invoice date."
        ),
        (
            "Termination. Either party may terminate this agreement with sixty (60) days "
            "written notice. Liability is capped at USD 100,000."
        ),
    ],
    "contract-b.pdf": [
        (
            "SERVICE AGREEMENT. The supplier shall deliver goods within fourteen (14) days "
            "of order. Payment terms are net 30 days from invoice date."
        ),
        (
            "Termination. Either party may terminate this agreement with ninety (90) days "
            "written notice. Liability is unlimited for gross negligence."
        ),
    ],
    "manual.pdf": [
        (
            "The Aurora thermostat includes a three-year limited warranty covering "
            "manufacturing defects in parts and labour."
        ),
        (
            "Replacement units are shipped within two business days by free courier. "
            "Support is available seven days a week by phone."
        ),
    ],
}


def build_corpus(outdir: Path) -> list[Path]:
    outdir.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, pages in CORPUS.items():
        path = outdir / name
        path.write_bytes(sample_pdf_bytes(pages))
        paths.append(path)
    return paths


def evaluate(qa_items: list[dict], *, k: int = 5) -> dict:
    with tempfile.TemporaryDirectory(prefix="docint-eval-") as tmp:
        tmp_path = Path(tmp)
        corpus_paths = build_corpus(tmp_path / "corpus")
        per_item: list[dict] = []
        with Workspace.open(tmp_path / "ws") as ws:
            results = ingest_paths(ws, corpus_paths, "default", Limits(extract_timeout_s=60))
            failures = [r for r in results if r["status"] == "error"]
            if failures:
                raise RuntimeError(f"corpus ingestion failed: {failures}")
            for item in qa_items:
                data = search_documents(ws, item["queries"], top_k=k, per_doc_max=3)
                relevant = {(entry["doc"], entry["page"]) for entry in item["relevant"]}
                retrieved = [(r["doc_name"], r["page"]) for r in data["results"]]
                hits = [hit for hit in retrieved[:k] if hit in relevant]
                recall = (len(set(hits) & relevant) / len(relevant)) if relevant else 0.0
                precision = len(hits) / k if k else 0.0
                reciprocal = 0.0
                for rank, hit in enumerate(retrieved[:k], start=1):
                    if hit in relevant:
                        reciprocal = 1.0 / rank
                        break
                per_item.append(
                    {
                        "id": item["id"],
                        "kind": item["kind"],
                        "evidence": data["evidence"]["level"],
                        "unmatched_terms": data["unmatched_terms"],
                        "relevant_pages_found": len(set(hits) & relevant),
                        "n_relevant": len(relevant),
                        "recall_at_k": round(recall, 4),
                        "precision_at_k": round(precision, 4),
                        "reciprocal_rank": round(reciprocal, 4),
                    }
                )

    def aggregate(items: list[dict]) -> dict:
        n = len(items)
        if n == 0:
            return {"n": 0, "recall_at_k": 0.0, "precision_at_k": 0.0, "mrr": 0.0}
        return {
            "n": n,
            "recall_at_k": round(sum(i["recall_at_k"] for i in items) / n, 4),
            "precision_at_k": round(sum(i["precision_at_k"] for i in items) / n, 4),
            "mrr": round(sum(i["reciprocal_rank"] for i in items) / n, 4),
        }

    positives = [i for i in per_item if i["kind"] != "negative"]
    negatives = [i for i in per_item if i["kind"] == "negative"]
    by_kind: dict[str, list[dict]] = defaultdict(list)
    for item in per_item:
        by_kind[item["kind"]].append(item)
    abstained = sum(1 for i in negatives if i["evidence"] in {"none", "weak"})
    overall = aggregate(positives)
    return {
        "n_questions": len(per_item),
        "k": k,
        **overall,
        "by_kind": {kind: aggregate(items) for kind, items in sorted(by_kind.items())},
        "negative_abstention": {
            "correct": abstained,
            "total": len(negatives),
            "accuracy": round(abstained / len(negatives), 4) if negatives else 0.0,
        },
        "items": per_item,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate BM25 lexical search (not semantic).")
    parser.add_argument(
        "--qa",
        default=str(Path(__file__).resolve().parent / "qa.jsonl"),
        help="QA dataset JSONL (default: eval/qa.jsonl beside this script)",
    )
    parser.add_argument("--k", type=int, default=5)
    args = parser.parse_args()
    qa_items = [
        json.loads(line)
        for line in Path(args.qa).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    print(json.dumps(evaluate(qa_items, k=args.k), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
