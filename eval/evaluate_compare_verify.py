"""Comparison + citation-verification evaluation (M2 step 2).

Reuses the deterministic corpus from ``evaluate_search.py``, then:

- runs ``verify_cases.json`` claims and scores status accuracy
  (a case passes only if the status matches exactly, and
  ``correct_page`` matches where specified);
- runs ``compare_cases.json`` and scores per-case status accuracy
  (expected status, plus expected fact-difference types present);
- runs ``report_cases.json`` through report validation + re-verification
  and scores accept/reject accuracy.

Prints one JSON report. ``accuracy`` is verified-claim accuracy;
compare accuracy is reported separately — differing values are
candidates for agent judgement, never asserted contradictions.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "src"))

from evaluate_search import build_corpus

from docint.compare import compare_documents
from docint.errors import DocintError
from docint.ingest import ingest_paths
from docint.report import build_report
from docint.safety import Limits
from docint.store import Workspace
from docint.verify import verify_citations


def evaluate(
    verify_cases: list[dict], compare_cases: list[dict], report_cases: list[dict] | None = None
) -> dict:
    report_cases = report_cases or []
    with tempfile.TemporaryDirectory(prefix="docint-eval2-") as tmp:
        tmp_path = Path(tmp)
        corpus_paths = build_corpus(tmp_path / "corpus")
        with Workspace.open(tmp_path / "ws") as ws:
            ingest_paths(ws, corpus_paths, "default", Limits(extract_timeout_s=60))
            by_name = {d["name"]: d["doc_id"] for d in ws.list_documents()}

            claims = [
                {"doc": c["doc"], "page": c["page"], "quote": c["quote"]} for c in verify_cases
            ]
            verified = verify_citations(ws, claims)["results"]
            verify_rows = []
            for case, result in zip(verify_cases, verified, strict=True):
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
                doc_ids = [by_name[name] for name in case["docs"]]
                data = compare_documents(ws, doc_ids, case["queries"], top_k_per_doc=3)
                aligned = data["aligned"][0]
                diff_types = {d["type"] for d in aligned["fact_differences"]}
                ok = (
                    aligned["status"] == case["expected_status"]
                    and set(case.get("expected_diff_types", [])) <= diff_types
                )
                compare_rows.append(
                    {
                        "id": case["id"],
                        "expected": case["expected_status"],
                        "actual": aligned["status"],
                        "diff_types": sorted(diff_types),
                        "pass": ok,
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

    return {
        "verification": {**accuracy(verify_rows), "cases": verify_rows},
        "comparison": {**accuracy(compare_rows), "cases": compare_rows},
        "report": {**accuracy(report_rows), "cases": report_rows},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate compare + citation verification.")
    parser.add_argument("--verify-cases", default=str(HERE / "verify_cases.json"))
    parser.add_argument("--compare-cases", default=str(HERE / "compare_cases.json"))
    parser.add_argument("--report-cases", default=str(HERE / "report_cases.json"))
    args = parser.parse_args()
    verify_cases = json.loads(Path(args.verify_cases).read_text(encoding="utf-8"))
    compare_cases = json.loads(Path(args.compare_cases).read_text(encoding="utf-8"))
    report_cases = json.loads(Path(args.report_cases).read_text(encoding="utf-8"))
    print(json.dumps(evaluate(verify_cases, compare_cases, report_cases), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
