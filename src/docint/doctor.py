"""Environment and workspace diagnostics (M1 step 3).

``run_doctor`` never raises for health problems — it reports them as
failed checks so the (later) CLI can render a JSON diagnosis. The
``--selftest`` path ingests a built-in sample PDF end-to-end in a
temporary workspace and cleans up after itself.

``sample_pdf_bytes`` is a tiny dependency-free PDF writer (uncompressed
content streams, correct xref offsets) used by the selftest and by tests,
so they need neither reportlab nor fixture files.
"""

from __future__ import annotations

import io
import sqlite3
import sys
import tempfile
import textwrap
from pathlib import Path

from .errors import DocintError
from .safety import Limits, resolve_workspace
from .store import Workspace


def _escape_pdf_text(text: str) -> str:
    latin1 = text.encode("latin-1", errors="replace").decode("latin-1")
    return latin1.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def sample_pdf_bytes(pages: list[str]) -> bytes:
    """Build a minimal valid multi-page text PDF from page strings."""
    if not pages:
        pages = [""]
    kids = " ".join(f"{3 + i} 0 R" for i in range(len(pages)))
    font_obj = 3 + 2 * len(pages)
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode("ascii"),
    ]
    for i, _ in enumerate(pages):
        content_obj = 3 + len(pages) + i
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Contents {content_obj} 0 R "
            f"/Resources << /Font << /F1 {font_obj} 0 R >> >> >>".encode("ascii")
        )
    for text in pages:
        lines: list[str] = []
        for raw_line in text.split("\n"):
            lines.extend(textwrap.wrap(raw_line, width=95) or [""])
        commands = ["BT /F1 11 Tf 50 800 Td"]
        for line in lines:
            commands.append(f"({_escape_pdf_text(line)}) Tj")
            commands.append("0 -14 Td")
        stream = ("\n".join(commands) + "\nET").encode("latin-1", errors="replace")
        objects.append(
            b"<< /Length "
            + str(len(stream)).encode("ascii")
            + b" >>\nstream\n"
            + stream
            + b"\nendstream"
        )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref_start = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        out.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_start}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return out.getvalue()


def _fts5_available() -> bool:
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        finally:
            conn.close()
        return True
    except sqlite3.Error:
        return False


def run_doctor(
    workspace: str | Path | None = None,
    *,
    selftest: bool = False,
    limits: Limits | None = None,
) -> dict:
    """Return a diagnostics dict; failed checks set ``ok`` False."""
    limits = limits or Limits()
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    py_ok = sys.version_info >= (3, 10)
    check("python", py_ok, sys.version.split()[0])

    pypdf_version = None
    try:
        import pypdf

        pypdf_version = getattr(pypdf, "__version__", "unknown")
        check("pypdf", True, str(pypdf_version))
    except ImportError:
        check("pypdf", False, "pypdf is not installed; run: pip install pypdf")

    fts5 = _fts5_available()
    check("sqlite", True, sqlite3.sqlite_version)
    check("fts5", fts5, "FTS5 available" if fts5 else "SQLite was built without FTS5")

    workspace_info = None
    if workspace is not None:
        try:
            resolved = resolve_workspace(workspace)
            with Workspace.open(resolved) as ws:
                workspace_info = {"path": str(resolved), **ws.integrity_report()}
            check("workspace", True, str(resolved))
        except DocintError as exc:
            workspace_info = {"path": str(workspace), "error": exc.code.value}
            check("workspace", False, f"{exc.code.value}: {exc.message}")
        except Exception:  # noqa: BLE001 - doctor reports, never raises
            workspace_info = {"path": str(workspace), "error": "INTERNAL"}
            check("workspace", False, "unexpected workspace failure")

    selftest_info = None
    if selftest:
        try:
            with tempfile.TemporaryDirectory(prefix="docint-doctor-") as tmp:
                from .ingest import ingest_paths

                sample = Path(tmp) / "selftest.pdf"
                sample.write_bytes(
                    sample_pdf_bytes(
                        [
                            "Doctor selftest. The warranty lasts three years.",
                            "Replacement units ship within two business days.",
                        ]
                    )
                )
                with Workspace.open(Path(tmp) / "ws") as ws:
                    results = ingest_paths(ws, [sample], "default", limits)
                    docs = ws.list_documents()
                ok = (
                    len(results) == 1
                    and results[0].get("status") == "indexed"
                    and len(docs) == 1
                    and docs[0]["page_count"] == 2
                )
            selftest_info = {"ok": ok, "detail": "ingested 1 sample document (2 pages)"}
            check("selftest", ok, selftest_info["detail"])
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            selftest_info = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"[:300]}
            check("selftest", False, selftest_info["detail"])

    return {
        "ok": all(c["ok"] for c in checks),
        "checks": checks,
        "python": sys.version.split()[0],
        "pypdf": pypdf_version,
        "sqlite": sqlite3.sqlite_version,
        "fts5": fts5,
        "workspace": workspace_info,
        "selftest": selftest_info,
    }
