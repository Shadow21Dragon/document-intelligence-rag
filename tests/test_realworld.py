"""Real-world corpus tests (M3 step 1).

Corpus: public RFC 9110 / RFC 9112 / IRS Form 1040 PDFs pinned by
SHA-256 in ``eval/realworld/corpus.json``. These tests pin both the
system's correct behaviour on realistic documents and its known
weaknesses (column-collapsed form extraction, repeated running
headers, stem-collision matches). They do not tune anything: metrics
below are the recorded M3 baseline.
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from docint.ingest import ingest_paths
from docint.safety import Limits
from docint.store import Workspace
from docint.verify import verify_citations

REPO = Path(__file__).resolve().parents[1]
CORPUS_DIR = REPO / "eval" / "realworld" / "corpus"
MANIFEST = json.loads((REPO / "eval" / "realworld" / "corpus.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def rw_workspace(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("realworld")
    paths = [CORPUS_DIR / name for name in sorted(p.name for p in CORPUS_DIR.glob("*.pdf"))]
    with Workspace.open(tmp / "ws") as ws:
        results = ingest_paths(ws, paths, "default", Limits(extract_timeout_s=120))
        assert all(r["status"] == "indexed" for r in results), results
        yield ws


def doc_id(ws, name):
    return next(d["doc_id"] for d in ws.list_documents() if d["name"] == name)


def verify_one(ws, doc, page, quote):
    return verify_citations(ws, [{"doc": doc, "page": page, "quote": quote}])["results"][0]


# -- provenance ---------------------------------------------------------------------


def test_corpus_manifest_matches_files_on_disk():
    assert len(MANIFEST["documents"]) == 3
    for entry in MANIFEST["documents"]:
        path = CORPUS_DIR / entry["file"]
        assert path.exists(), entry["file"]
        data = path.read_bytes()
        assert len(data) == entry["bytes"]
        assert hashlib.sha256(data).hexdigest() == entry["sha256"]


def test_corpus_ingested_with_expected_shape(rw_workspace):
    docs = {d["name"]: d for d in rw_workspace.list_documents()}
    assert docs["rfc9110.pdf"]["page_count"] == 194
    assert docs["rfc9112.pdf"]["page_count"] == 46
    assert docs["irs-f1040.pdf"]["page_count"] == 2
    assert rw_workspace.counts()["documents"] == 3
    assert rw_workspace.counts()["chunks"] > 400  # RFC 9110 alone chunks to ~400


# -- extraction weaknesses (pinned, documented) ---------------------------------------


def test_irs_form_extraction_collapses_columns(rw_workspace):
    # Known weakness: multi-column form layout is read as one flattened
    # stream, joining words across columns ("Form1040 2026U.S.").
    pages = rw_workspace.get_pages(doc_id(rw_workspace, "irs-f1040.pdf"))
    assert "Form1040" in pages[0]["text"]
    assert "2026U.S." in pages[0]["text"]
    # The standard-deduction amount is detached from its label by column
    # reading order (the $ figure appears before the line-12e label).
    text2 = pages[1]["text"]
    assert "$24,150" in text2
    assert text2.index("$24,150") < text2.index("12e Standard deduction")


def test_rfc_running_headers_repeat_on_almost_every_page(rw_workspace):
    # Known weakness: repeated headers/footers pollute every chunk and
    # are verifiable as "exact" citations on any page.
    pages = rw_workspace.get_pages(doc_id(rw_workspace, "rfc9112.pdf"))
    with_header = [p for p in pages if "RFC 9112 HTTP/1.1 June 2022" in p["text"]]
    assert len(with_header) >= 40


# -- adversarial citation verification on real text -------------------------------------


def test_real_wrong_page_and_correct_page_recovery(rw_workspace):
    quote = (
        "The chunked transfer coding wraps content in order to transfer it "
        "as a series of chunks, each with"
    )
    result = verify_one(rw_workspace, "rfc9112.pdf", 20, quote)
    assert result["status"] == "wrong_page"
    assert result["correct_page"] == 21
    assert result["verified"] is False


def test_real_altered_status_code_quote_fails(rw_workspace):
    quote = (
        "The 405 (Not Found) status code indicates that the origin server did not "
        "find a current representation for the target resource or is not willing "
        "to disclose that one exists."
    )
    result = verify_one(rw_workspace, "rfc9110.pdf", 138, quote)
    assert result["verified"] is False
    assert result["status"] == "partial_match"


def test_real_fabricated_quote_not_found(rw_workspace):
    result = verify_one(
        rw_workspace,
        "rfc9112.pdf",
        21,
        "Every chunked message must include a purple elephant trailer field.",
    )
    assert result["status"] == "not_found" and result["verified"] is False


def test_repeated_header_quote_verifies_on_any_page_known_weakness(rw_workspace):
    # Pins the boilerplate limitation: the running header is exact text on
    # (almost) every page, so page-specific citation of it means little.
    for page in (7, 30):
        result = verify_one(rw_workspace, "rfc9112.pdf", page, "RFC 9112 HTTP/1.1 June 2022")
        assert result["status"] == "exact"
        assert result["verified"] is True


def test_misleading_numerical_similarity_irs_line_numbers(rw_workspace):
    exact = verify_one(
        rw_workspace,
        "irs-f1040.pdf",
        2,
        "15 Subtract line 14 from line 11b. If zero or less, enter -0-. "
        "This is your taxable income",
    )
    assert exact["status"] == "exact" and exact["verified"] is True

    # One digit changed (line 15 -> line 16): numerically similar, must fail.
    altered = verify_one(
        rw_workspace,
        "irs-f1040.pdf",
        2,
        "16 Subtract line 14 from line 11b. If zero or less, enter -0-. "
        "This is your taxable income",
    )
    assert altered["verified"] is False
    assert altered["status"] in {"partial_match", "not_found"}


def test_near_match_safe_definition_alteration_fails(rw_workspace):
    result = verify_one(
        rw_workspace,
        "rfc9110.pdf",
        72,
        'Request methods are considered "safe" if their defined semantics are '
        "essentially read/write;",
    )
    assert result["verified"] is False
    assert result["status"] in {"partial_match", "not_found"}


# -- recorded evaluation baseline ---------------------------------------------------------


def test_realworld_evaluation_baseline():
    proc = subprocess.run(
        [sys.executable, str(REPO / "eval" / "realworld" / "evaluate_realworld.py")],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    report = json.loads(proc.stdout)

    assert report["corpus"] == {"documents": 3, "chunks": 503}
    search = report["search"]
    assert search["n"] == 10  # answerable only
    assert search["recall_at_k"] == 0.9
    assert search["precision_at_k"] == 0.28
    assert search["mrr"] == 0.7833
    assert search["by_kind"]["positive"]["recall_at_k"] == 1.0
    assert search["by_kind"]["positive"]["mrr"] == 1.0
    assert search["by_kind"]["numerical"]["recall_at_k"] == 1.0
    assert search["by_kind"]["paraphrase"]["recall_at_k"] == 0.5
    assert search["evidence_accuracy"] == {"correct": 12, "total": 13, "accuracy": 0.9231}

    assert report["verification"]["correct"] == 8
    assert report["verification"]["accuracy"] == 1.0
    # M3 step 2 evidence gate: both designed insufficient-evidence cases now
    # classify correctly (was 2/4 before the gate; see eval/realworld/README).
    assert report["comparison"]["correct"] == 4
    assert report["comparison"]["accuracy"] == 1.0
    assert report["report"]["correct"] == 4
    assert report["report"]["accuracy"] == 1.0

    # Failures are reported separately, never hidden.
    failures = report["failures"]
    assert failures["verification"] == []
    assert failures["report"] == []
    assert failures["search"] == ["safe-paraphrase", "max-payload"]
    assert failures["evidence"] == ["max-payload"]
    assert failures["comparison"] == []
