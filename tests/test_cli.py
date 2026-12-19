"""CLI contract tests (M1 step 4).

Both in-process (``docint.cli.main``) and subprocess (``python -m docint``
via ``helpers.run_cli``, from a different cwd) invocations must emit
exactly one JSON envelope on stdout with stable exit codes. Errors also
produce a human-readable line on stderr.
"""

import json
import subprocess

from helpers import run_cli, write_pdf

import docint.extract as extract_mod
from docint.cli import main
from docint.store import DB_FILENAME

TEXT = (
    "The supplier shall deliver goods within thirty days of order. Payment terms are net 45 days."
)


def run_json(capsys, argv):
    code = main(argv)
    out, err = capsys.readouterr()
    payload = json.loads(out)  # stdout must be exactly one JSON object
    assert out.count("\n") == 1
    return code, payload, err


def assert_envelope(payload, command):
    assert payload["schema"] == "docint/1"
    assert payload["command"] == command
    assert isinstance(payload["warnings"], list)
    assert isinstance(payload["elapsed_ms"], int)


def write_corrupt_workspace(path):
    path.mkdir(parents=True)
    (path / DB_FILENAME).write_bytes(b"not a database")


# -- doctor --------------------------------------------------------------------


def test_doctor_selftest_in_process(tmp_path, capsys):
    ws = tmp_path / "ws"
    code, payload, _ = run_json(capsys, ["--workspace", str(ws), "doctor", "--selftest"])
    assert code == 0
    assert_envelope(payload, "doctor")
    assert payload["ok"] is True and payload["data"]["ok"] is True
    assert payload["data"]["selftest"]["ok"] is True


def test_doctor_unhealthy_workspace_exit4_with_data(tmp_path, capsys):
    ws = tmp_path / "ws"
    write_corrupt_workspace(ws)
    code, payload, _ = run_json(capsys, ["--workspace", str(ws), "doctor"])
    assert code == 4
    assert payload["ok"] is False  # doctor's ok mirrors health
    assert payload["data"]["ok"] is False
    assert any(c["name"] == "workspace" and not c["ok"] for c in payload["data"]["checks"])


def test_doctor_subprocess(tmp_path):
    code, payload, _, _ = run_cli(
        ["--workspace", str(tmp_path / "ws"), "doctor", "--selftest"], cwd=tmp_path
    )
    assert code == 0
    assert_envelope(payload, "doctor")
    assert payload["data"]["ok"] is True


# -- ingest / list / remove / purge lifecycle (subprocess, restart-safe) --------


def test_full_lifecycle_across_processes(tmp_path):
    pdf_file = write_pdf(tmp_path / "contract.pdf", TEXT)
    ws = str(tmp_path / "ws")

    code, payload, _, _ = run_cli(["--workspace", ws, "ingest", str(pdf_file)], cwd=tmp_path)
    assert code == 0 and payload["ok"] is True
    result = payload["data"]["results"][0]
    assert result["status"] == "indexed" and result["pages"] == 1
    doc_id = result["doc_id"]

    # separate process: persistence across restarts
    code, payload, _, _ = run_cli(["--workspace", ws, "list"], cwd=tmp_path)
    assert code == 0
    docs = payload["data"]["documents"]
    assert len(docs) == 1 and docs[0]["doc_id"] == doc_id and docs[0]["name"] == "contract.pdf"

    code, payload, _, _ = run_cli(["--workspace", ws, "list", "--doc", doc_id], cwd=tmp_path)
    assert code == 0 and payload["data"]["document"]["doc_id"] == doc_id

    # duplicate ingest is a successful no-op
    code, payload, _, _ = run_cli(["--workspace", ws, "ingest", str(pdf_file)], cwd=tmp_path)
    assert code == 0 and payload["data"]["results"][0]["status"] == "duplicate"

    code, payload, _, _ = run_cli(["--workspace", ws, "remove", doc_id], cwd=tmp_path)
    assert code == 0 and payload["data"] == {"removed": [doc_id], "missing": []}

    code, payload, _, _ = run_cli(["--workspace", ws, "list"], cwd=tmp_path)
    assert payload["data"]["documents"] == []


def test_ingest_from_different_cwd_with_relative_workspace(tmp_path):
    pdf_file = write_pdf(tmp_path / "a.pdf", TEXT)
    code, payload, _, _ = run_cli(["--workspace", "relws", "ingest", str(pdf_file)], cwd=tmp_path)
    assert code == 0, payload
    assert (tmp_path / "relws" / DB_FILENAME).exists()


def test_flags_after_subcommand_also_work(tmp_path, capsys):
    pdf_file = write_pdf(tmp_path / "a.pdf", TEXT)
    code, payload, _ = run_json(
        capsys, ["ingest", "--workspace", str(tmp_path / "ws"), str(pdf_file)]
    )
    assert code == 0 and payload["data"]["results"][0]["status"] == "indexed"


# -- error paths -----------------------------------------------------------------


def test_missing_and_malformed_files_are_per_file_errors(tmp_path, capsys):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    code, payload, err = run_json(
        capsys,
        [
            "--workspace",
            str(tmp_path / "ws"),
            "ingest",
            str(tmp_path / "missing.pdf"),
            str(bad),
        ],
    )
    assert code == 3 and payload["ok"] is False
    assert_envelope(payload, "ingest")
    codes = [r["code"] for r in payload["data"]["results"]]
    assert codes == ["FILE_NOT_FOUND", "NOT_A_PDF"]
    assert payload["error"]["code"] == "FILE_NOT_FOUND"
    assert "docint: FILE_NOT_FOUND" in err  # human line on stderr


def test_invalid_collection_rejected_before_workspace_created(tmp_path, capsys):
    pdf_file = write_pdf(tmp_path / "a.pdf", TEXT)
    ws = tmp_path / "ws"
    code, payload, _ = run_json(
        capsys, ["--workspace", str(ws), "--collection", "../evil", "ingest", str(pdf_file)]
    )
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"
    assert not ws.exists()


def test_remove_validates_ids_before_touching_workspace(tmp_path, capsys):
    ws = tmp_path / "ws"
    code, payload, _ = run_json(capsys, ["--workspace", str(ws), "remove", "../evil"])
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"
    assert not ws.exists()


def test_remove_unknown_and_list_unknown_exit3(tmp_path, capsys):
    ws = str(tmp_path / "ws")
    unknown = "0123456789abcdef"
    code, payload, _ = run_json(capsys, ["--workspace", ws, "remove", unknown])
    assert code == 3 and payload["error"]["code"] == "UNKNOWN_DOC"
    assert payload["data"] == {"removed": [], "missing": [unknown]}

    code, payload, _ = run_json(capsys, ["--workspace", ws, "list", "--doc", unknown])
    assert code == 3 and payload["error"]["code"] == "UNKNOWN_DOC"

    code, payload, _ = run_json(capsys, ["--workspace", ws, "list", "--doc", "not-valid"])
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"


def test_purge_requires_all_flag(tmp_path, capsys):
    pdf_file = write_pdf(tmp_path / "a.pdf", TEXT)
    ws = str(tmp_path / "ws")
    code, _, _ = run_json(capsys, ["--workspace", ws, "ingest", str(pdf_file)])
    assert code == 0
    code, payload, _ = run_json(capsys, ["--workspace", ws, "purge"])
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"
    code, payload, _ = run_json(capsys, ["--workspace", ws, "purge", "--all"])
    assert code == 0 and payload["data"]["purged"]["documents"] == 1
    assert payload["data"]["counts"] == {"documents": 0, "chunks": 0, "collections": 0}


def test_no_command_and_unknown_command_are_json_exit2(tmp_path):
    code, payload, _, err = run_cli([], cwd=tmp_path)
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"
    assert "INVALID_ARGUMENT" in err

    code, payload, _, _ = run_cli(["bogus"], cwd=tmp_path)
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"

    code, payload, _, _ = run_cli(["ingest"], cwd=tmp_path)  # missing required PATHs
    assert code == 2 and payload["error"]["code"] == "INVALID_ARGUMENT"
    assert_envelope(payload, "ingest")


def test_malformed_worker_json_is_handled_as_internal(tmp_path, capsys, monkeypatch):
    """Malformed JSON from the extraction worker must surface as a clean
    per-file INTERNAL error inside a valid JSON envelope (exit 3)."""
    pdf_file = write_pdf(tmp_path / "a.pdf", TEXT)
    garbage = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"{not json", stderr=b"")
    monkeypatch.setattr(extract_mod.subprocess, "run", lambda *a, **k: garbage)
    code, payload, _ = run_json(
        capsys, ["--workspace", str(tmp_path / "ws"), "ingest", str(pdf_file)]
    )
    assert code == 3
    assert payload["data"]["results"][0]["code"] == "INTERNAL"
    assert payload["error"]["code"] == "INTERNAL"


def test_corrupt_workspace_ingest_is_clean_error(tmp_path, capsys):
    ws = tmp_path / "ws"
    write_corrupt_workspace(ws)
    pdf_file = write_pdf(tmp_path / "a.pdf", TEXT)
    code, payload, err = run_json(capsys, ["--workspace", str(ws), "ingest", str(pdf_file)])
    assert code == 4
    assert payload["error"]["code"] == "WORKSPACE_ERROR"
    assert "WORKSPACE_ERROR" in err
