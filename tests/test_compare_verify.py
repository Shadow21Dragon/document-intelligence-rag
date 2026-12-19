"""Compare + citation-verification tests (M2 step 2), incl. adversarial cases."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from helpers import run_cli, write_pdf

from docint.cli import main
from docint.compare import compare_documents, extract_facts
from docint.errors import DocintError
from docint.ingest import ingest_paths
from docint.safety import Limits
from docint.store import Workspace
from docint.verify import verify_citations

LIMITS = Limits(extract_timeout_s=60)
REPO = Path(__file__).resolve().parents[1]

# Pages are kept short so sentences sit on single stored lines (the sample
# PDF builder wraps at 95 chars); exact-substring claims therefore stay exact.
CONTRACT_A = [
    "Payment terms are net 45 days from invoice date.",
    "Liability is capped at USD 100,000.",
    "Either party may terminate with sixty (60) days written notice.",
]
CONTRACT_B = [
    "Payment terms are net 30 days from invoice date.",
    "Liability is unlimited for gross negligence.",
    "Either party may terminate with ninety (90) days written notice.",
]
MANUAL = [
    "The thermostat includes a three-year warranty covering manufacturing defects.",
    "Replacement units are shipped within two business days by free courier.",
]


@pytest.fixture
def workspace(tmp_path):
    paths = [
        write_pdf(tmp_path / "contract-a.pdf", *CONTRACT_A),
        write_pdf(tmp_path / "contract-b.pdf", *CONTRACT_B),
        write_pdf(tmp_path / "manual.pdf", *MANUAL),
        write_pdf(
            tmp_path / "repeat.pdf",
            "Same sentence here for testing purposes today.",
            "Same sentence here for testing purposes today.",
        ),
    ]
    with Workspace.open(tmp_path / "ws") as ws:
        ingest_paths(ws, [str(p) for p in paths], "default", LIMITS)
        yield ws


def doc_id(workspace, name):
    return next(d["doc_id"] for d in workspace.list_documents() if d["name"] == name)


def verify_one(workspace, claim):
    return verify_citations(workspace, [claim])["results"][0]


# -- citation verification ---------------------------------------------------------


def test_verify_exact_and_normalized(workspace):
    a = doc_id(workspace, "contract-a.pdf")
    exact = verify_one(
        workspace, {"doc": a, "page": 2, "quote": "Liability is capped at USD 100,000."}
    )
    assert exact["status"] == "exact" and exact["verified"] is True

    spaced = verify_one(
        workspace, {"doc": a, "page": 2, "quote": "Liability  is   capped at USD 100,000."}
    )
    assert spaced["status"] == "normalized" and spaced["verified"] is True

    by_name = verify_one(
        workspace,
        {"doc": "contract-a.pdf", "page": 2, "quote": "Liability is capped at USD 100,000."},
    )
    assert by_name["status"] == "exact" and by_name["doc_id"] == a


def test_verify_wrong_page_fails_and_reports_correct_page(workspace):
    a = doc_id(workspace, "contract-a.pdf")
    result = verify_one(
        workspace, {"doc": a, "page": 1, "quote": "Liability is capped at USD 100,000."}
    )
    assert result["status"] == "wrong_page"
    assert result["verified"] is False
    assert result["correct_page"] == 2


def test_verify_fabricated_altered_and_wrong_document_fail(workspace):
    a = doc_id(workspace, "contract-a.pdf")
    b = doc_id(workspace, "contract-b.pdf")

    fabricated = verify_one(
        workspace,
        {"doc": a, "page": 1, "quote": "The supplier shall deliver a purple elephant by bicycle."},
    )
    assert fabricated["status"] == "not_found" and fabricated["verified"] is False

    altered = verify_one(
        workspace, {"doc": a, "page": 2, "quote": "Liability is capped at USD 999,999."}
    )
    assert altered["status"] == "partial_match" and altered["verified"] is False

    # A real quote from A cited against B must not pass.
    wrong_doc = verify_one(
        workspace, {"doc": b, "page": 2, "quote": "Liability is capped at USD 100,000."}
    )
    assert wrong_doc["status"] == "not_found" and wrong_doc["verified"] is False


def test_verify_unknown_doc_and_invalid_claims(workspace):
    unknown = verify_one(workspace, {"doc": "0123456789abcdef", "page": 1, "quote": "Anything."})
    assert unknown["status"] == "unknown_doc" and unknown["verified"] is False

    for claim in (
        {"doc": "contract-a.pdf", "page": 0, "quote": "text"},
        {"doc": "contract-a.pdf", "page": 1, "quote": "  "},
        {"doc": "contract-a.pdf", "page": "2", "quote": "text"},
        "not-a-dict",
    ):
        result = verify_one(workspace, claim)
        assert result["status"] == "invalid_claim" and result["verified"] is False

    with pytest.raises(DocintError) as e:
        verify_citations(workspace, [])
    assert e.value.code == "INVALID_ARGUMENT"


def test_verify_duplicate_passage_cited_on_correct_page(workspace):
    r = doc_id(workspace, "repeat.pdf")
    quote = "Same sentence here for testing purposes today."
    for page in (1, 2):
        result = verify_one(workspace, {"doc": r, "page": page, "quote": quote})
        assert result["status"] == "exact" and result["verified"] is True


def test_verify_summary_counts(workspace):
    a = doc_id(workspace, "contract-a.pdf")
    data = verify_citations(
        workspace,
        [
            {"doc": a, "page": 2, "quote": "Liability is capped at USD 100,000."},
            {"doc": a, "page": 1, "quote": "Liability is capped at USD 100,000."},
            {"doc": a, "page": 1, "quote": "Invented entirely by the claimant today."},
        ],
    )
    assert data["summary"] == {
        "total": 3,
        "verified": 1,
        "unverified": 2,
        "by_status": {"exact": 1, "wrong_page": 1, "not_found": 1},
        "all_verified": False,
    }


# -- compare -------------------------------------------------------------------------


def test_compare_differing_payment_terms(workspace):
    a, b = doc_id(workspace, "contract-a.pdf"), doc_id(workspace, "contract-b.pdf")
    data = compare_documents(workspace, [a, b], ["payment terms net days invoice"], top_k_per_doc=1)
    aligned = data["aligned"][0]
    assert aligned["status"] == "differing_values"
    assert set(aligned["by_doc"].keys()) == {a, b}
    for doc_entry in aligned["by_doc"].values():
        for passage in doc_entry["results"]:
            assert passage["page"] >= 1 and passage["doc_id"] in {a, b}
    diffs = {d["type"]: d for d in aligned["fact_differences"]}
    assert "duration" in diffs
    assert "45 days" in diffs["duration"]["values_by_doc"][a]
    assert "30 days" in diffs["duration"]["values_by_doc"][b]
    assert diffs["duration"]["pages_by_doc"][a] == [1]
    assert "not a proven contradiction" in diffs["duration"]["note"]


def test_compare_insufficient_evidence_never_invents_contradiction(workspace):
    manual, a = doc_id(workspace, "manual.pdf"), doc_id(workspace, "contract-a.pdf")
    data = compare_documents(workspace, [manual, a], ["warranty defects"])
    aligned = data["aligned"][0]
    assert aligned["status"] == "insufficient_evidence"
    assert "contract-a.pdf" in aligned["status_reason"]
    assert aligned["by_doc"][a]["results"] == []
    # No fact difference is asserted about the document that lacks the topic.
    assert all(a not in d["values_by_doc"] for d in aligned["fact_differences"])


def test_compare_shared_values(tmp_path):
    p1 = write_pdf(tmp_path / "x.pdf", "Payment terms are net 30 days from invoice date.")
    p2 = write_pdf(tmp_path / "y.pdf", "Payment terms are net 30 days from invoice date. Always.")
    with Workspace.open(tmp_path / "ws") as ws:
        ingest_paths(ws, [str(p1), str(p2)], "default", LIMITS)
        ids = [d["doc_id"] for d in ws.list_documents()]
        data = compare_documents(ws, ids, ["payment terms net"])
        aligned = data["aligned"][0]
        assert aligned["status"] == "shared_values"
        assert aligned["agreements"], aligned
        assert aligned["fact_differences"] == []


def test_compare_requires_two_distinct_documents(workspace):
    a = doc_id(workspace, "contract-a.pdf")
    with pytest.raises(DocintError) as e:
        compare_documents(workspace, [a, a], ["payment"])
    assert e.value.code == "INVALID_ARGUMENT"
    with pytest.raises(DocintError) as e:
        compare_documents(workspace, [a, "0123456789abcdef"], ["payment"])
    assert e.value.code == "UNKNOWN_DOC"


def test_extract_facts_types():
    facts = extract_facts("Cap USD 100,000 and 12.5% fee within 30 days by 2026-01-15.")
    by_type = {f["type"]: f["value"] for f in facts}
    assert "USD 100,000" in by_type["amount"]
    assert by_type["percent"] == "12.5%"
    assert by_type["duration"] == "30 days"
    assert by_type["date"] == "2026-01-15"


# -- CLI -------------------------------------------------------------------------------


def _cli_json(capsys, argv):
    code = main(argv)
    out, err = capsys.readouterr()
    return code, json.loads(out), err


def _ingest_contracts(tmp_path, capsys):
    a = write_pdf(tmp_path / "contract-a.pdf", *CONTRACT_A)
    b = write_pdf(tmp_path / "contract-b.pdf", *CONTRACT_B)
    ws = str(tmp_path / "ws")
    code, payload, _ = _cli_json(capsys, ["--workspace", ws, "ingest", str(a), str(b)])
    assert code == 0
    ids = {r["name"]: r["doc_id"] for r in payload["data"]["results"]}
    return ws, ids


def test_cli_compare(tmp_path, capsys):
    ws, ids = _ingest_contracts(tmp_path, capsys)
    code, payload, _ = _cli_json(
        capsys,
        [
            "--workspace",
            ws,
            "compare",
            "--docs",
            f"{ids['contract-a.pdf']},{ids['contract-b.pdf']}",
            "--query",
            "payment terms net days invoice",
        ],
    )
    assert code == 0 and payload["command"] == "compare"
    assert payload["data"]["untrusted_content"] is True
    assert payload["data"]["aligned"][0]["status"] == "differing_values"

    code, payload, _ = _cli_json(
        capsys,
        ["--workspace", ws, "compare", "--docs", ids["contract-a.pdf"], "--query", "payment"],
    )
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"

    code, payload, _ = _cli_json(
        capsys,
        [
            "--workspace",
            ws,
            "compare",
            "--docs",
            f"{ids['contract-a.pdf']},0123456789abcdef",
            "--query",
            "payment",
        ],
    )
    assert code == 3 and payload["error"]["code"] == "UNKNOWN_DOC"


def test_cli_verify_exit_codes(tmp_path, capsys):
    ws, ids = _ingest_contracts(tmp_path, capsys)
    a = ids["contract-a.pdf"]

    good = tmp_path / "good.json"
    good.write_text(
        json.dumps(
            {"claims": [{"doc": a, "page": 2, "quote": "Liability is capped at USD 100,000."}]}
        ),
        encoding="utf-8",
    )
    code, payload, _ = _cli_json(capsys, ["--workspace", ws, "verify", "--input", str(good)])
    assert code == 0 and payload["data"]["summary"]["all_verified"] is True

    bad = tmp_path / "bad.json"
    bad.write_text(
        json.dumps(
            {"claims": [{"doc": a, "page": 1, "quote": "Liability is capped at USD 100,000."}]}
        ),
        encoding="utf-8",
    )
    code, payload, err = _cli_json(capsys, ["--workspace", ws, "verify", "--input", str(bad)])
    assert code == 3 and payload["error"]["code"] == "CITATION_UNVERIFIED"
    assert payload["data"]["results"][0]["status"] == "wrong_page"
    assert "CITATION_UNVERIFIED" in err


def test_cli_verify_malformed_json_and_missing_file(tmp_path, capsys):
    ws = tmp_path / "ws"
    malformed = tmp_path / "malformed.json"
    malformed.write_text("{ not json", encoding="utf-8")
    code, payload, _ = _cli_json(
        capsys, ["--workspace", str(ws), "verify", "--input", str(malformed)]
    )
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"
    assert not ws.exists()  # parsed before opening: no side effects

    wrong_shape = tmp_path / "wrong.json"
    wrong_shape.write_text(json.dumps({"nope": []}), encoding="utf-8")
    code, payload, _ = _cli_json(
        capsys, ["--workspace", str(ws), "verify", "--input", str(wrong_shape)]
    )
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"
    assert not ws.exists()

    code, payload, _ = _cli_json(
        capsys, ["--workspace", str(ws), "verify", "--input", str(tmp_path / "missing.json")]
    )
    assert code == 3 and payload["error"]["code"] == "FILE_NOT_FOUND"


def test_cli_verify_subprocess_roundtrip(tmp_path, capsys):
    ws, _ids = _ingest_contracts(tmp_path, capsys)
    claims = tmp_path / "claims.json"
    claims.write_text(
        json.dumps(
            {
                "claims": [
                    {
                        "doc": "contract-a.pdf",
                        "page": 2,
                        "quote": "Liability is capped at USD 100,000.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    code, payload, _, _ = run_cli(
        ["--workspace", ws, "verify", "--input", str(claims)], cwd=tmp_path
    )
    assert code == 0 and payload["data"]["summary"]["verified"] == 1


# -- evaluation ------------------------------------------------------------------------


def test_evaluate_compare_verify_accuracy():
    proc = subprocess.run(
        [sys.executable, str(REPO / "eval" / "evaluate_compare_verify.py")],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["verification"] == {
        "correct": 7,
        "total": 7,
        "accuracy": 1.0,
        "cases": report["verification"]["cases"],
    }
    assert report["comparison"]["correct"] == 4
    assert report["comparison"]["accuracy"] == 1.0
