"""Evidence-aware comparison gate regressions (M3 step 2, fixing W3).

A document must not count as retrieved for a comparison merely because
one generic or stem-colliding term matched (e.g. porter ``coding`` ->
``code`` matching "ZIP code"). The gate requires partial/strong
evidence and >=0.34 IDF-weighted top-passage coverage — the evidence
module's existing weak/partial boundary, not a metric-tuned value.
Insufficient documents stay visible in ``by_doc`` (never silently
discarded) and absence is never reported as disagreement.
"""

import pytest
from helpers import write_pdf

from docint.compare import compare_documents
from docint.ingest import ingest_paths
from docint.safety import Limits
from docint.store import Workspace

LIMITS = Limits(extract_timeout_s=60)


@pytest.fixture(scope="module")
def gate_workspace(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("compare-gate")
    files = {
        "zip.pdf": ["Enter your ZIP code and routing code in the boxes below."],
        "chunked.pdf": ["The chunked transfer coding wraps content in a series of chunks."],
        "contract-a.pdf": [
            "Payment terms are net 45 days from invoice date.",
            "Either party may terminate this agreement with sixty (60) days written notice.",
        ],
        "contract-b.pdf": [
            "Payment terms are net 30 days from invoice date.",
            "Withdrawal requires sixty (60) days written notice to cancel.",
        ],
        "generic.pdf": ["Send the invoice to accounts payable for processing."],
        "mixed-a.pdf": [
            "Payment terms are net 45 days from invoice date.",
            "The extended warranty lasts 300 days from purchase. Spare parts are available.",
        ],
        "mixed-b.pdf": ["Payment terms are net 30 days from invoice date."],
        "warranty-word.pdf": ["The warranty of accuracy of this translation is limited by law."],
        "coverage-word.pdf": ["Coverage of the inspection begins after signing."],
    }
    paths = [write_pdf(tmp / name, *pages) for name, pages in files.items()]
    with Workspace.open(tmp / "ws") as ws:
        ingest_paths(ws, [str(p) for p in paths], "default", LIMITS)
        yield ws


def doc_id(ws, name):
    return next(d["doc_id"] for d in ws.list_documents() if d["name"] == name)


def aligned(ws, names, queries, **kwargs):
    ids = [doc_id(ws, n) for n in names]
    return compare_documents(ws, ids, queries, **kwargs)


# -- stem-collision / generic single-term matches ---------------------------------


def test_coding_vs_zip_code_false_match_is_insufficient(gate_workspace):
    data = aligned(gate_workspace, ["zip.pdf", "chunked.pdf"], ["chunked transfer coding"])
    entry = data["aligned"][0]
    assert entry["status"] == "insufficient_evidence"
    zip_id = doc_id(gate_workspace, "zip.pdf")
    # The weak match stays visible (not silently discarded)...
    assert entry["by_doc"][zip_id]["results"]
    # ...but fails the gate: stem-matched 'coding' only, low coverage.
    gate = entry["by_doc"][zip_id]["sufficiency"]
    assert gate["sufficient"] is False
    assert gate["top_matched_terms"] == ["coding"]
    assert gate["top_coverage"] < 0.34
    assert gate["evidence_level"] == "weak"
    assert entry["by_doc"][doc_id(gate_workspace, "chunked.pdf")]["sufficient"] is True
    assert "zip.pdf" in entry["status_reason"]


def test_one_term_or_match_is_insufficient(gate_workspace):
    data = aligned(gate_workspace, ["generic.pdf", "contract-a.pdf"], ["payment terms invoice"])
    entry = data["aligned"][0]
    assert entry["status"] == "insufficient_evidence"
    generic_id = doc_id(gate_workspace, "generic.pdf")
    assert entry["by_doc"][generic_id]["sufficient"] is False
    assert entry["by_doc"][doc_id(gate_workspace, "contract-a.pdf")]["sufficient"] is True


def test_unrelated_warranty_coverage_vocabulary_is_insufficient(gate_workspace):
    data = aligned(
        gate_workspace,
        ["warranty-word.pdf", "coverage-word.pdf"],
        ["warranty defects coverage"],
    )
    entry = data["aligned"][0]
    assert entry["status"] == "insufficient_evidence"  # both sides fail the gate
    for name in ("warranty-word.pdf", "coverage-word.pdf"):
        assert entry["by_doc"][doc_id(gate_workspace, name)]["sufficient"] is False
    assert entry["fact_differences"] == []


# -- legitimate comparisons survive ----------------------------------------------------


def test_genuine_differing_numerical_values_preserved(gate_workspace):
    data = aligned(
        gate_workspace,
        ["contract-a.pdf", "contract-b.pdf"],
        ["payment terms net days invoice"],
        top_k_per_doc=1,
    )
    entry = data["aligned"][0]
    assert entry["status"] == "differing_values"
    assert all(d["sufficient"] for d in entry["by_doc"].values())
    diffs = {d["type"]: d for d in entry["fact_differences"]}
    a = doc_id(gate_workspace, "contract-a.pdf")
    assert "45 days" in diffs["duration"]["values_by_doc"][a]


def test_differently_worded_relevant_evidence_passes_gate(gate_workspace):
    # Doc A says "terminate ... sixty (60) days written notice"; doc B says
    # "Withdrawal requires sixty (60) days written notice to cancel."
    # Each synonym query is honestly single-sided; the shared-vocabulary
    # query ("sixty days written notice") is where both documents are
    # sufficiently retrieved despite their different wording.
    data = aligned(
        gate_workspace,
        ["contract-a.pdf", "contract-b.pdf"],
        [
            "terminate agreement notice",
            "cancel withdrawal notice",
            "sixty days written notice",
        ],
    )
    plain, synonym, shared = data["aligned"]
    assert plain["by_doc"][doc_id(gate_workspace, "contract-b.pdf")]["sufficient"] is False
    assert synonym["by_doc"][doc_id(gate_workspace, "contract-a.pdf")]["sufficient"] is False
    assert all(d["sufficient"] for d in shared["by_doc"].values())
    assert shared["status"] == "shared_values"  # both say sixty (60) days
    shared_values = {a["value"] for a in shared["agreements"] if a["type"] == "duration"}
    assert any("60" in v for v in shared_values)


def test_mixed_relevant_and_irrelevant_passages_do_not_manufacture_diffs(gate_workspace):
    data = aligned(
        gate_workspace,
        ["mixed-a.pdf", "mixed-b.pdf"],
        ["payment terms invoice days"],
        top_k_per_doc=3,
    )
    entry = data["aligned"][0]
    assert entry["status"] == "differing_values"
    all_values = [
        v for d in entry["fact_differences"] for vs in d["values_by_doc"].values() for v in vs
    ]
    assert "45 days" in all_values
    # The irrelevant 300-day warranty passage has low coverage for this
    # query and must not contribute facts.
    assert not any("300" in v for v in all_values)


def test_insufficient_in_one_document_only(gate_workspace):
    data = aligned(
        gate_workspace, ["contract-a.pdf", "generic.pdf"], ["terminate agreement sixty days notice"]
    )
    entry = data["aligned"][0]
    assert entry["status"] == "insufficient_evidence"
    assert entry["by_doc"][doc_id(gate_workspace, "contract-a.pdf")]["sufficient"] is True
    assert entry["by_doc"][doc_id(gate_workspace, "generic.pdf")]["sufficient"] is False
    # No differing-value verdict is manufactured from the missing side.
    assert all(
        doc_id(gate_workspace, "generic.pdf") not in d["values_by_doc"]
        for d in entry["fact_differences"]
    )
