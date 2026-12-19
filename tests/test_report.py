"""Report validation/rendering tests (M2 step 3).

The host agent authors findings from search/compare output; docint
must structurally validate them, re-verify every citation, and render
JSON/Markdown that visibly distinguishes verified facts, candidate
disagreements, missing evidence and unverified claims.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from helpers import run_cli, write_pdf

from docint.cli import main
from docint.compare import compare_documents
from docint.errors import DocintError
from docint.ingest import ingest_paths
from docint.report import build_report, validate_report_structure
from docint.safety import Limits
from docint.store import Workspace

LIMITS = Limits(extract_timeout_s=60)
REPO = Path(__file__).resolve().parents[1]

CONTRACT_A = [
    "Payment terms are net 45 days from invoice date.",
    "Liability is capped at USD 100,000.",
]
CONTRACT_B = [
    "Payment terms are net 30 days from invoice date.",
    "Liability is unlimited for gross negligence.",
]


@pytest.fixture
def workspace(tmp_path):
    a = write_pdf(tmp_path / "contract-a.pdf", *CONTRACT_A)
    b = write_pdf(tmp_path / "contract-b.pdf", *CONTRACT_B)
    with Workspace.open(tmp_path / "ws") as ws:
        ingest_paths(ws, [str(a), str(b)], "default", LIMITS)
        yield ws


def doc_id(workspace, name):
    return next(d["doc_id"] for d in workspace.list_documents() if d["name"] == name)


def supported_report(workspace):
    return {
        "title": "Liability",
        "question": "Is liability capped?",
        "findings": [
            {
                "id": "F1",
                "statement": "Liability is capped at USD 100,000 in contract A.",
                "status": "supported",
                "citations": [
                    {
                        "doc": doc_id(workspace, "contract-a.pdf"),
                        "page": 2,
                        "quote": "Liability is capped at USD 100,000.",
                    }
                ],
            }
        ],
        "conflicts": [],
        "gaps": [],
    }


def conflicting_report(workspace):
    a, b = doc_id(workspace, "contract-a.pdf"), doc_id(workspace, "contract-b.pdf")
    return {
        "title": "Payment terms differ",
        "findings": [
            {
                "id": "F1",
                "statement": "Payment terms differ between the contracts.",
                "status": "conflicting",
                "citations": [
                    {
                        "doc": a,
                        "page": 1,
                        "quote": "Payment terms are net 45 days from invoice date.",
                    },
                    {
                        "doc": b,
                        "page": 1,
                        "quote": "Payment terms are net 30 days from invoice date.",
                    },
                ],
            }
        ],
        "conflicts": [
            {
                "topic": "Payment term (days)",
                "positions": [
                    {
                        "doc": a,
                        "page": 1,
                        "quote": "Payment terms are net 45 days from invoice date.",
                        "claim": "Contract A allows 45 days.",
                    },
                    {
                        "doc": b,
                        "page": 1,
                        "quote": "Payment terms are net 30 days from invoice date.",
                        "claim": "Contract B allows 30 days.",
                    },
                ],
            }
        ],
        "gaps": ["Governing law was not found in either contract."],
    }


# -- happy paths ---------------------------------------------------------------------


def test_build_report_supported_and_markdown(workspace):
    built = build_report(workspace, supported_report(workspace))
    report, markdown = built["report"], built["markdown"]
    assert report["summary"] == {
        "findings": 1,
        "conflicts": 0,
        "gaps": 0,
        "citations_total": 1,
        "citations_verified": 1,
        "citations_unverified": 0,
        "all_verified": True,
    }
    citation = report["findings"][0]["citations"][0]
    assert citation["verification"] == {"status": "exact", "verified": True, "match_kind": "exact"}
    assert citation["doc_name"] == "contract-a.pdf"
    assert "# Liability" in markdown
    assert "verified (exact)" in markdown
    assert "USD 100,000" in markdown


def test_build_report_conflicting_from_compare_results(workspace):
    # Ground the report in an actual compare run first (agent workflow).
    a, b = doc_id(workspace, "contract-a.pdf"), doc_id(workspace, "contract-b.pdf")
    comparison = compare_documents(workspace, [a, b], ["payment terms net days invoice"])
    assert comparison["aligned"][0]["status"] == "differing_values"

    built = build_report(workspace, conflicting_report(workspace))
    report, markdown = built["report"], built["markdown"]
    assert report["summary"]["citations_verified"] == 4
    assert report["summary"]["all_verified"] is True
    assert "candidate disagreement" in markdown
    assert "Governing law was not found" in markdown  # gap preserved, not a conclusion


def test_empty_evidence_report_stays_not_found(workspace):
    report = {
        "title": "Colour check",
        "findings": [
            {
                "id": "F1",
                "statement": "The goods colour is stated in the contract.",
                "status": "not_found",
                "citations": [],
            }
        ],
        "conflicts": [],
        "gaps": ["No colour is mentioned in either contract."],
    }
    built = build_report(workspace, report)
    assert built["report"]["findings"][0]["status"] == "not_found"
    assert built["report"]["summary"]["citations_total"] == 0
    assert built["report"]["summary"]["all_verified"] is True  # vacuously: nothing unverified
    assert "not found (insufficient evidence)" in built["markdown"]
    assert "No colour is mentioned" in built["markdown"]


# -- rejection paths ---------------------------------------------------------------------


def test_fabricated_and_wrong_page_citations_marked_unverified(workspace):
    report = supported_report(workspace)
    report["findings"][0]["citations"] = [
        {
            "doc": doc_id(workspace, "contract-a.pdf"),
            "page": 1,
            "quote": "The supplier shall deliver a purple elephant by bicycle.",
        },
        {
            "doc": doc_id(workspace, "contract-a.pdf"),
            "page": 1,
            "quote": "Liability is capped at USD 100,000.",
        },
    ]
    built = build_report(workspace, report)
    statuses = [c["verification"]["status"] for c in built["report"]["findings"][0]["citations"]]
    assert statuses == ["not_found", "wrong_page"]
    assert built["report"]["summary"]["all_verified"] is False
    assert "UNVERIFIED (not_found)" in built["markdown"]
    assert "UNVERIFIED (wrong_page)" in built["markdown"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r["findings"][0].update(citations=[]),  # factual finding, no reference
        lambda r: r["findings"][0].update(status="maybe"),
        lambda r: r["findings"][0].update(status="conflicting"),  # needs >=2 citations
        lambda r: r["findings"].append(dict(r["findings"][0])),  # duplicate id
        lambda r: r["findings"][0]["citations"][0].update(page="2"),
        lambda r: r["findings"][0].update(extra_key=1),
        lambda r: r.update(unknown_top=1),
        lambda r: r.update(findings=[], conflicts=[], gaps=[]),  # entirely empty
        lambda r: r.update(
            conflicts=[
                {"topic": "T", "positions": [{"doc": "x", "page": 1, "quote": "q", "claim": "c"}]}
            ]
        ),  # <2 positions
    ],
)
def test_structure_validation_rejects(workspace, mutate):
    report = supported_report(workspace)
    mutate(report)
    with pytest.raises(DocintError) as e:
        validate_report_structure(report)
    assert e.value.code == "INVALID_ARGUMENT"


def test_non_object_report_rejected():
    with pytest.raises(DocintError) as e:
        validate_report_structure([1, 2, 3])
    assert e.value.code == "INVALID_ARGUMENT"


# -- CLI -----------------------------------------------------------------------------------


def _cli_json(capsys, argv):
    code = main(argv)
    out, err = capsys.readouterr()
    return code, json.loads(out), err


def _write_report(tmp_path, name, payload):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _setup_ws(tmp_path, capsys):
    a = write_pdf(tmp_path / "contract-a.pdf", *CONTRACT_A)
    b = write_pdf(tmp_path / "contract-b.pdf", *CONTRACT_B)
    ws = str(tmp_path / "ws")
    code, payload, _ = _cli_json(capsys, ["--workspace", ws, "ingest", str(a), str(b)])
    assert code == 0
    ids = {r["name"]: r["doc_id"] for r in payload["data"]["results"]}
    return ws, ids


def test_cli_report_json_and_md(tmp_path, capsys):
    ws, ids = _setup_ws(tmp_path, capsys)
    report = {
        "title": "Liability",
        "findings": [
            {
                "id": "F1",
                "statement": "Liability is capped at USD 100,000.",
                "status": "supported",
                "citations": [
                    {
                        "doc": ids["contract-a.pdf"],
                        "page": 2,
                        "quote": "Liability is capped at USD 100,000.",
                    }
                ],
            }
        ],
        "gaps": [],
    }
    path = _write_report(tmp_path, "report.json", report)

    code, payload, _ = _cli_json(capsys, ["--workspace", ws, "report", "--input", str(path)])
    assert code == 0 and payload["command"] == "report"
    assert payload["data"]["summary"]["all_verified"] is True
    assert payload["data"]["findings"][0]["citations"][0]["doc_name"] == "contract-a.pdf"

    code, payload, _ = _cli_json(
        capsys, ["--workspace", ws, "report", "--input", str(path), "--format", "md"]
    )
    assert code == 0 and payload["data"]["format"] == "md"
    assert payload["data"]["markdown"].startswith("# Liability")


def test_cli_report_fabricated_rejected_unless_allowed(tmp_path, capsys):
    ws, ids = _setup_ws(tmp_path, capsys)
    report = {
        "findings": [
            {
                "id": "F1",
                "statement": "Elephants are delivered by bicycle.",
                "status": "supported",
                "citations": [
                    {
                        "doc": ids["contract-a.pdf"],
                        "page": 1,
                        "quote": "The supplier shall deliver a purple elephant by bicycle.",
                    }
                ],
            }
        ]
    }
    path = _write_report(tmp_path, "report.json", report)

    code, payload, _ = _cli_json(capsys, ["--workspace", ws, "report", "--input", str(path)])
    assert code == 3 and payload["error"]["code"] == "CITATION_UNVERIFIED"
    assert payload["data"]["summary"]["citations_unverified"] == 1

    code, payload, _ = _cli_json(
        capsys,
        ["--workspace", ws, "report", "--input", str(path), "--allow-unverified", "--format", "md"],
    )
    assert code == 0 and payload["ok"] is True
    assert "UNVERIFIED" in payload["data"]["markdown"]


def test_cli_report_missing_reference_and_malformed_inputs(tmp_path, capsys):
    ws = tmp_path / "ws"
    missing_ref = _write_report(
        tmp_path,
        "missing.json",
        {
            "findings": [
                {
                    "id": "F1",
                    "statement": "Unsupported claim.",
                    "status": "supported",
                    "citations": [],
                }
            ]
        },
    )
    code, payload, _ = _cli_json(
        capsys, ["--workspace", str(ws), "report", "--input", str(missing_ref)]
    )
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"
    assert not ws.exists()  # structure validated before opening

    malformed = tmp_path / "malformed.json"
    malformed.write_text("{nope", encoding="utf-8")
    code, payload, _ = _cli_json(
        capsys, ["--workspace", str(ws), "report", "--input", str(malformed)]
    )
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"
    assert not ws.exists()


def test_cli_report_out_confinement_and_overwrite(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)  # --out is confined to cwd or workspace
    ws, ids = _setup_ws(tmp_path, capsys)
    report = {
        "findings": [
            {
                "id": "F1",
                "statement": "Liability is capped at USD 100,000.",
                "status": "supported",
                "citations": [
                    {
                        "doc": ids["contract-a.pdf"],
                        "page": 2,
                        "quote": "Liability is capped at USD 100,000.",
                    }
                ],
            }
        ]
    }
    path = _write_report(tmp_path, "report.json", report)
    out = tmp_path / "out.md"

    code, payload, _ = _cli_json(
        capsys,
        ["--workspace", ws, "report", "--input", str(path), "--format", "md", "--out", str(out)],
    )
    assert code == 0 and payload["data"]["written_to"] == str(out.resolve())
    assert out.read_text(encoding="utf-8").startswith("# Document Intelligence Report")

    # second write without --force is refused
    code, payload, _ = _cli_json(
        capsys,
        ["--workspace", ws, "report", "--input", str(path), "--format", "md", "--out", str(out)],
    )
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"

    # --force overwrites
    code, payload, _ = _cli_json(
        capsys,
        [
            "--workspace",
            ws,
            "report",
            "--input",
            str(path),
            "--format",
            "md",
            "--out",
            str(out),
            "--force",
        ],
    )
    assert code == 0

    # outside cwd+workspace is refused
    outside = tmp_path.parent / "docint-report-escape.md"
    code, payload, _ = _cli_json(
        capsys,
        ["--workspace", ws, "report", "--input", str(path), "--out", str(outside)],
    )
    assert code == 3 and payload["error"]["code"] == "UNSAFE_PATH"
    assert not outside.exists()


def test_cli_report_subprocess_roundtrip(tmp_path, capsys):
    ws, ids = _setup_ws(tmp_path, capsys)
    path = _write_report(
        tmp_path,
        "report.json",
        {
            "title": "Check",
            "findings": [
                {
                    "id": "F1",
                    "statement": "Liability is capped at USD 100,000.",
                    "status": "supported",
                    "citations": [
                        {
                            "doc": ids["contract-a.pdf"],
                            "page": 2,
                            "quote": "Liability is capped at USD 100,000.",
                        }
                    ],
                }
            ],
        },
    )
    code, payload, _, _ = run_cli(
        ["--workspace", ws, "report", "--input", str(path), "--format", "md"], cwd=tmp_path
    )
    assert code == 0 and payload["ok"] is True
    assert "verified (exact)" in payload["data"]["markdown"]


# -- evaluation ------------------------------------------------------------------------------


def test_evaluate_report_accuracy():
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
    assert report["report"]["correct"] == 4
    assert report["report"]["total"] == 4
    assert report["report"]["accuracy"] == 1.0
    assert report["verification"]["accuracy"] == 1.0
    assert report["comparison"]["accuracy"] == 1.0
