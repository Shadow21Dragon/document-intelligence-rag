"""Store / ingest / doctor tests (M1 step 3).

Uses the dependency-free ``doctor.sample_pdf_bytes`` builder (via
``tests.helpers``) so these tests exercise the real extraction worker
without reportlab.
"""

import os
import sqlite3

import pytest
from helpers import write_pdf

from docint.doctor import run_doctor, sample_pdf_bytes
from docint.errors import DocintError
from docint.ingest import ingest_paths
from docint.safety import Limits
from docint.store import DB_FILENAME, Workspace

TEXT_A = (
    "The supplier shall deliver goods within thirty days of order. Payment terms are net 45 days."
)
TEXT_B = (
    "Either party may terminate this agreement with sixty days written notice. Liability is capped."
)
LIMITS = Limits(extract_timeout_s=60)


def test_ingest_and_list_roundtrip(tmp_path):
    f = write_pdf(tmp_path / "contract.pdf", TEXT_A, TEXT_B)
    with Workspace.open(tmp_path / "ws") as ws:
        res = ingest_paths(ws, [str(f)], "default", LIMITS)
        assert res[0]["status"] == "indexed"
        assert res[0]["pages"] == 2 and res[0]["chunks"] == 2
        doc_id = res[0]["doc_id"]
        assert len(doc_id) == 16
        docs = ws.list_documents()
        assert len(docs) == 1 and docs[0]["name"] == "contract.pdf"
        assert docs[0]["page_count"] == 2
        assert ws.counts() == {"documents": 1, "chunks": 2, "collections": 1}
        assert ws.fts_count("terminate") == 1
        assert ws.fts_count("nonexistentterm") == 0


def test_persistence_across_reopen(tmp_path):
    f = write_pdf(tmp_path / "a.pdf", TEXT_A)
    with Workspace.open(tmp_path / "ws") as ws:
        ingest_paths(ws, [str(f)], "default", LIMITS)
    with Workspace.open(tmp_path / "ws") as ws:  # simulated restart
        docs = ws.list_documents()
        assert len(docs) == 1
        pages = ws.get_pages(docs[0]["doc_id"])
        assert len(pages) == 1 and "thirty days" in pages[0]["text"]


def test_duplicate_content_is_idempotent(tmp_path):
    f1 = write_pdf(tmp_path / "one.pdf", TEXT_A)
    f2 = write_pdf(tmp_path / "two.pdf", TEXT_A)  # same bytes, different name
    with Workspace.open(tmp_path / "ws") as ws:
        r1 = ingest_paths(ws, [str(f1)], "default", LIMITS)[0]
        r2 = ingest_paths(ws, [str(f1)], "default", LIMITS)[0]
        r3 = ingest_paths(ws, [str(f2)], "default", LIMITS)[0]
        assert r1["status"] == "indexed"
        assert r2["status"] == "duplicate" and r2["doc_id"] == r1["doc_id"]
        assert r3["status"] == "duplicate" and r3["doc_id"] == r1["doc_id"]
        assert ws.counts()["documents"] == 1
        assert len(ws.list_documents()) == 1


def test_partial_failure_batch_continues(tmp_path):
    good = write_pdf(tmp_path / "good.pdf", TEXT_A)
    not_pdf = tmp_path / "notes.txt"
    not_pdf.write_bytes(b"hello, not a pdf")
    missing = tmp_path / "missing.pdf"
    big = write_pdf(tmp_path / "big.pdf", TEXT_B)
    with Workspace.open(tmp_path / "ws") as ws:
        res = ingest_paths(ws, [str(good), str(not_pdf), str(missing)], "default", LIMITS)
        assert [r["status"] for r in res] == ["indexed", "error", "error"]
        assert res[1]["code"] == "NOT_A_PDF"
        assert res[2]["code"] == "FILE_NOT_FOUND"
        assert ws.counts()["documents"] == 1
        # oversized per-file failure is also isolated
        res2 = ingest_paths(ws, [str(big)], "default", Limits(max_file_bytes=100))
        assert res2[0]["status"] == "error" and res2[0]["code"] == "FILE_TOO_LARGE"
        assert ws.counts()["documents"] == 1  # failed ingest stored nothing (atomic)


def test_invalid_collection_and_empty_batch_rejected(tmp_path):
    f = write_pdf(tmp_path / "a.pdf", TEXT_A)
    with Workspace.open(tmp_path / "ws") as ws:
        with pytest.raises(DocintError) as e:
            ingest_paths(ws, [str(f)], "../evil", LIMITS)
        assert e.value.code == "INVALID_ARGUMENT"
        with pytest.raises(DocintError):
            ingest_paths(ws, [], "default", LIMITS)


def test_remove_and_purge(tmp_path):
    f1 = write_pdf(tmp_path / "a.pdf", TEXT_A)
    f2 = write_pdf(tmp_path / "b.pdf", TEXT_B)
    with Workspace.open(tmp_path / "ws") as ws:
        ingest_paths(ws, [str(f1), str(f2)], "default", LIMITS)
        doc_id = ws.list_documents()[0]["doc_id"]
        assert ws.remove_document(doc_id) is True
        assert ws.remove_document(doc_id) is False
        assert ws.counts()["documents"] == 1
        with pytest.raises(DocintError) as e:
            ws.get_document(doc_id)
        assert e.value.code == "UNKNOWN_DOC"
        before = ws.purge()
        assert before["documents"] == 1
        assert ws.counts() == {"documents": 0, "chunks": 0, "collections": 0}
        assert ws.fts_count("terminate") == 0


def test_malformed_database_rejected_cleanly(tmp_path):
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    (ws_dir / DB_FILENAME).write_bytes(b"this is not a sqlite database at all")
    with pytest.raises(DocintError) as e:
        Workspace.open(ws_dir)
    assert e.value.code == "WORKSPACE_ERROR"
    # doctor reports corruption instead of raising
    report = run_doctor(ws_dir)
    assert report["ok"] is False
    assert any(c["name"] == "workspace" and not c["ok"] for c in report["checks"])


def test_newer_schema_version_rejected(tmp_path):
    ws_dir = tmp_path / "ws"
    with Workspace.open(ws_dir):
        pass
    conn = sqlite3.connect(str(ws_dir / DB_FILENAME))
    conn.execute("UPDATE meta SET value = '999' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    with pytest.raises(DocintError) as e:
        Workspace.open(ws_dir)
    assert e.value.code == "SCHEMA_MISMATCH"


def test_truncated_database_rejected(tmp_path):
    f = write_pdf(tmp_path / "a.pdf", TEXT_A)
    ws_dir = tmp_path / "ws"
    with Workspace.open(ws_dir) as ws:
        ingest_paths(ws, [str(f)], "default", LIMITS)
    db = ws_dir / DB_FILENAME
    data = db.read_bytes()
    db.write_bytes(data[: max(10, len(data) // 3)])
    with pytest.raises(DocintError) as e:
        Workspace.open(ws_dir)
    assert e.value.code in {"WORKSPACE_ERROR", "SCHEMA_MISMATCH"}


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
def test_ingest_symlink_refused_by_default(tmp_path):
    real = write_pdf(tmp_path / "real.pdf", TEXT_A)
    link = tmp_path / "link.pdf"
    link.symlink_to(real)
    with Workspace.open(tmp_path / "ws") as ws:
        res = ingest_paths(ws, [str(link)], "default", LIMITS)
        assert res[0]["status"] == "error" and res[0]["code"] == "UNSAFE_PATH"
        assert ws.counts()["documents"] == 0


def test_doctor_reports_environment_and_selftest(tmp_path):
    report = run_doctor(tmp_path / "ws", selftest=True)
    assert report["ok"] is True, report["checks"]
    assert report["fts5"] is True
    assert report["selftest"] == {"ok": True, "detail": "ingested 1 sample document (2 pages)"}
    names = {c["name"] for c in report["checks"]}
    assert {"python", "packaging", "pypdf", "sqlite", "fts5", "workspace", "selftest"} <= names


def test_sample_pdf_builder_roundtrips_through_extractor():
    from docint.extract import extract_pdf

    doc = extract_pdf(sample_pdf_bytes([TEXT_A, TEXT_B]), LIMITS)
    assert doc.page_count == 2
    assert "thirty days" in doc.pages[0] and "terminate" in doc.pages[1]
