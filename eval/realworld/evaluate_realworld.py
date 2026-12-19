"""Real-world PDF evaluation (M3 step 1).

Ingests the public corpus in ``corpus/`` (see ``corpus.json`` for
provenance) into a temporary workspace and scores, without tuning
any thresholds to the results:

- search: recall@k / precision@k / MRR by kind, plus evidence
  classification (answerable cases expect ``partial``/``strong``;
  unanswerable cases expect abstention ``none``/``weak``);
- citation verification status accuracy;
- comparison status accuracy;
- report accept/reject accuracy.

Failures are listed separately per section (``failures``) with the
actual vs expected values. Retrieval is lexical BM25, not semantic;
retrieved text is never treated as proof of semantic support.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))

from docint.compare import compare_documents
from docint.errors import DocintError
from docint.ingest import ingest_paths
from docint.report import build_report
from docint.safety import Limits
from docint.search import search_documents
from docint.store import Workspace
from docint.verify import verify_citations


def _aggregate(items: list[dict]) -> dict:
    n = len(items)
    if n == 0:
        return {"n": 0, "recall_at_k": 0.0, "precision_at_k": 0.0, "mrr": 0.0}
    return {
        "n": n,
        "recall_at_k": round(sum(i["recall_at_k"] for i in items) / n, 4),
        "precision_at_k": round(sum(i["precision_at_k"] for i in items) / n, 4),
        "mrr": round(sum(i["reciprocal_rank"] for i in items) / n, 4),
    }


def evaluate(
    corpus_dir: Path,
    qa_items: list[dict],
    verify_cases: list[dict],
    compare_cases: list[dict],
    report_cases: list[dict],
    *,
    k: int = 5,
) -> dict:
    corpus_paths = sorted(corpus_dir.glob("*.pdf"))
    if not corpus_paths:
        raise RuntimeError(f"no PDFs found in {corpus_dir}")
    with tempfile.TemporaryDirectory(prefix="docint-realworld-") as tmp:
        tmp_path = Path(tmp)
        with Workspace.open(tmp_path / "ws") as ws:
            ingested = ingest_paths(ws, corpus_paths, "default", Limits(extract_timeout_s=120))
            failures_ingest = [r for r in ingested if r["status"] == "error"]
            if failures_ingest:
                raise RuntimeError(f"corpus ingestion failures: {failures_ingest}")
            by_name = {d["name"]: d["doc_id"] for d in ws.list_documents()}
            counts = ws.counts()

            search_rows = []
            for item in qa_items:
                data = search_documents(ws, item["queries"], top_k=k, per_doc_max=3)
                relevant = {(e["doc"], e["page"]) for e in item["relevant"]}
                retrieved = [(r["doc_name"], r["page"]) for r in data["results"]]
                hits = [h for h in retrieved[:k] if h in relevant]
                recall = len(set(hits) & relevant) / len(relevant) if relevant else 0.0
                reciprocal = 0.0
                for rank, hit in enumerate(retrieved[:k], start=1):
                    if hit in relevant:
                        reciprocal = 1.0 / rank
                        break
                level = data["evidence"]["level"]
                if item["expected_evidence"] == "supported":
                    evidence_ok = level in {"partial", "strong"}
                else:
                    evidence_ok = level in {"none", "weak"}
                search_rows.append(
                    {
                        "id": item["id"],
                        "kind": item["kind"],
                        "evidence": level,
                        "evidence_ok": evidence_ok,
                        "unmatched_terms": data["unmatched_terms"],
                        "top_results": [
                            {"doc": name, "page": page} for name, page in retrieved[:3]
                        ],
                        "recall_at_k": round(recall, 4),
                        "precision_at_k": round(len(hits) / k, 4) if k else 0.0,
                        "reciprocal_rank": round(reciprocal, 4),
                        # Answerable: full recall. Unanswerable: correct abstention.
                        "pass": (recall == 1.0) if relevant else evidence_ok,
                    }
                )

            verify_rows = []
            claims = [
                {"doc": c["doc"], "page": c["page"], "quote": c["quote"]} for c in verify_cases
            ]
            for case, result in zip(
                verify_cases, verify_citations(ws, claims)["results"], strict=True
            ):
                ok = result["status"] == case["expected_status"]
                if "expected_correct_page" in case:
                    ok = ok and result.get("correct_page") == case["expected_correct_page"]
                verify_rows.append(
                    {
                        "id": case["id"],
                        "expected": case["expected_status"],
                        "actual": result["status"],
                        "verified": result["verified"],
                        "pass": ok,
                    }
                )

            compare_rows = []
            for case in compare_cases:
                data = compare_documents(
                    ws, [by_name[n] for n in case["docs"]], case["queries"], top_k_per_doc=3
                )
                aligned = data["aligned"][0]
                compare_rows.append(
                    {
                        "id": case["id"],
                        "expected": case["expected_status"],
                        "actual": aligned["status"],
                        "diff_types": sorted(d["type"] for d in aligned["fact_differences"]),
                        "pass": aligned["status"] == case["expected_status"],
                    }
                )

            report_rows = []
            for case in report_cases:
                try:
                    built = build_report(ws, case["report"])
                    outcome = (
                        "accepted"
                        if built["report"]["summary"]["all_verified"]
                        else "rejected_unverified"
                    )
                except DocintError as exc:
                    outcome = (
                        "rejected_invalid"
                        if exc.code.value == "INVALID_ARGUMENT"
                        else "rejected_other"
                    )
                report_rows.append(
                    {
                        "id": case["id"],
                        "expected": case["expected_outcome"],
                        "actual": outcome,
                        "pass": outcome == case["expected_outcome"],
                    }
                )

    def accuracy(rows):
        correct = sum(1 for r in rows if r["pass"])
        return {
            "correct": correct,
            "total": len(rows),
            "accuracy": round(correct / len(rows), 4) if rows else 0.0,
        }

    answerable = [r for r in search_rows if r["kind"] != "unanswerable"]
    by_kind: dict[str, list[dict]] = defaultdict(list)
    for row in search_rows:
        by_kind[row["kind"]].append(row)
    failures = {
        "search": [r["id"] for r in search_rows if not r["pass"]],
        "evidence": [r["id"] for r in search_rows if not r["evidence_ok"]],
        "verification": [r["id"] for r in verify_rows if not r["pass"]],
        "comparison": [r["id"] for r in compare_rows if not r["pass"]],
        "report": [r["id"] for r in report_rows if not r["pass"]],
    }
    return {
        "corpus": {"documents": counts["documents"], "chunks": counts["chunks"]},
        "k": k,
        "search": {
            **_aggregate(answerable),
            "by_kind": {kind: _aggregate(rows) for kind, rows in sorted(by_kind.items())},
            "evidence_accuracy": accuracy([{"pass": r["evidence_ok"]} for r in search_rows]),
            "cases": search_rows,
        },
        "verification": {**accuracy(verify_rows), "cases": verify_rows},
        "comparison": {**accuracy(compare_rows), "cases": compare_rows},
        "report": {**accuracy(report_rows), "cases": report_rows},
        "failures": failures,
    }


def _load_jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Real-world PDF evaluation (lexical BM25).")
    parser.add_argument("--corpus-dir", default=str(HERE / "corpus"))
    parser.add_argument("--k", type=int, default=5)
    args = parser.parse_args()
    report = evaluate(
        Path(args.corpus_dir),
        _load_jsonl(HERE / "qa.jsonl"),
        json.loads((HERE / "verify_cases.json").read_text(encoding="utf-8")),
        json.loads((HERE / "compare_cases.json").read_text(encoding="utf-8")),
        json.loads((HERE / "report_cases.json").read_text(encoding="utf-8")),
        k=args.k,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
