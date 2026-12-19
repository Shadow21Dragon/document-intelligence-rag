"""Evaluation harness tests (M2 step 1): run eval/evaluate_search.py headless."""

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def test_evaluate_search_metrics():
    proc = subprocess.run(
        [sys.executable, str(REPO / "eval" / "evaluate_search.py"), "--k", "5"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["n_questions"] == 12 and report["k"] == 5
    # Answerable set (incl. the deliberately unexpanded paraphrase) and kinds.
    assert report["by_kind"]["positive"]["recall_at_k"] == 1.0
    assert report["by_kind"]["positive"]["mrr"] == 1.0
    assert report["by_kind"]["paraphrase"]["recall_at_k"] == 1.0
    # Lexical limit, reported honestly: no shared vocabulary, no retrieval.
    assert report["by_kind"]["paraphrase_unexpanded"]["recall_at_k"] == 0.0
    assert report["recall_at_k"] == 0.875
    assert report["mrr"] == 0.875
    assert report["precision_at_k"] > 0  # precision@5 is capped by few relevant chunks
    # Abstention: 3 of 4 negatives (the lexical colour trap is 'partial').
    assert report["negative_abstention"] == {"correct": 3, "total": 4, "accuracy": 0.75}
