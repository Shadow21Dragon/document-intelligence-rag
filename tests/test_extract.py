"""Extraction tests (M1 step 2).

Covers legacy-parity cleaning, malformed/encrypted/scanned/empty handling,
parent-side resource caps (byte/page/timeout) around the isolated worker,
and explicit Windows-vs-POSIX limit behaviour. The POSIX rlimit path is
only asserted on POSIX; on Windows the enforced limits are the byte cap,
page cap and timeout, and a dedicated test pins the absence of preexec.
"""

import io
import json
import os
import subprocess
import textwrap
from pathlib import Path

import pytest

import docint.extract as extract_mod
from docint.chunk import chunk_pages
from docint.errors import DocintError
from docint.extract import _posix_preexec, clean_text, extract_pdf
from docint.safety import Limits

GOLDEN = json.loads(
    (Path(__file__).parent / "golden" / "legacy_golden.json").read_text(encoding="utf-8")
)

LONG = (
    "The supplier shall deliver goods within thirty days of order. "
    "Payment terms are net 45 days from the invoice date."
)


def canvas_pdf(page_texts: list[str | None]) -> bytes:
    """Build a PDF with one canvas page per entry; None = blank page."""
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for text in page_texts:
        if text:
            y = 750
            for line in textwrap.wrap(text, width=80):
                c.drawString(50, y, line)
                y -= 15
        c.showPage()
    c.save()
    return buf.getvalue()


def paragraph_pdf(*pages: str) -> bytes:
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate

    buf = io.BytesIO()
    styles = getSampleStyleSheet()
    story = []
    for i, text in enumerate(pages):
        story.append(Paragraph(text.replace("\n", "<br/>"), styles["Normal"]))
        if i < len(pages) - 1:
            story.append(PageBreak())
    SimpleDocTemplate(buf, pagesize=LETTER).build(story)
    return buf.getvalue()


# -- cleaning parity ---------------------------------------------------------


def test_clean_text_matches_legacy_golden_exactly():
    for name, case in GOLDEN["clean"].items():
        assert clean_text(case["input"]) == case["output"], f"clean case {name!r} diverged"


def test_clean_text_unicode_cases():
    assert clean_text("ｆｉｎｄ １２３") == "find 123"  # NFKC full-width
    assert "ﬁ" not in clean_text("ﬁle ﬂow")  # ligatures expanded


# -- happy path --------------------------------------------------------------


def test_extract_pages_labels_and_empty_page_tracking():
    doc = extract_pdf(canvas_pdf([LONG, None, LONG]))
    assert doc.page_count == 3
    assert doc.page_labels == ("1", "2", "3")
    assert doc.empty_pages == (2,)
    assert "thirty days" in doc.pages[0]
    assert doc.pages[1] == ""


def test_extract_unicode_text_from_pdf():
    doc = extract_pdf(paragraph_pdf("Le café résumé covers naïve ﬁles and façade details. " * 3))
    assert "café" in doc.pages[0]
    assert "ﬁ" not in doc.pages[0]


def test_extract_then_chunk_page_isolation():
    doc = extract_pdf(paragraph_pdf(LONG, "Liability is capped at one hundred thousand dollars."))
    chunks = chunk_pages(list(doc.pages), "0123456789abcdef")
    assert {c.page for c in chunks} == {1, 2}


# -- failure modes ------------------------------------------------------------


def test_malformed_inputs_rejected():
    with pytest.raises(DocintError) as e:
        extract_pdf(b"this is not a pdf at all")
    assert e.value.code == "MALFORMED_PDF"
    with pytest.raises(DocintError) as e:
        extract_pdf(b"%PDF-1.4 garbage garbage garbage")
    assert e.value.code in {"MALFORMED_PDF", "EMPTY_PDF"}


def test_empty_bytes_rejected_without_worker():
    with pytest.raises(DocintError) as e:
        extract_pdf(b"")
    assert e.value.code == "EMPTY_PDF"


def test_textless_pdf_is_empty_not_scanned():
    buf = io.BytesIO()
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(buf)
    c.rect(50, 50, 400, 400, fill=1)
    c.showPage()
    c.save()
    with pytest.raises(DocintError) as e:
        extract_pdf(buf.getvalue())
    assert e.value.code == "EMPTY_PDF"


def test_thin_text_pdf_is_scanned():
    with pytest.raises(DocintError) as e:
        extract_pdf(canvas_pdf(["hi", None, None, None]))
    assert e.value.code == "SCANNED_PDF"


def test_encrypted_pdf_rejected():
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    writer.encrypt("owner-password-test")
    buf = io.BytesIO()
    writer.write(buf)
    with pytest.raises(DocintError) as e:
        extract_pdf(buf.getvalue())
    assert e.value.code == "ENCRYPTED_PDF"


# -- resource limits (parent side) --------------------------------------------


def test_oversized_input_rejected_before_worker_starts(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("worker must not start for oversized input")

    monkeypatch.setattr(extract_mod.subprocess, "run", forbidden)
    with pytest.raises(DocintError) as e:
        extract_pdf(paragraph_pdf(LONG), Limits(max_file_bytes=100))
    assert e.value.code == "FILE_TOO_LARGE"


def test_too_many_pages_rejected():
    with pytest.raises(DocintError) as e:
        extract_pdf(paragraph_pdf(LONG, LONG, LONG), Limits(max_pages=2))
    assert e.value.code == "TOO_MANY_PAGES"


def test_worker_timeout_mapped(monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired(cmd="worker", timeout=k.get("timeout", 1))

    monkeypatch.setattr(extract_mod.subprocess, "run", slow)
    with pytest.raises(DocintError) as e:
        extract_pdf(paragraph_pdf(LONG), Limits(extract_timeout_s=1))
    assert e.value.code == "EXTRACTION_TIMEOUT"
    assert e.value.retryable is True


def test_worker_crash_and_garbage_output_mapped_internal(monkeypatch):
    crashed = subprocess.CompletedProcess(args=[], returncode=3, stdout=b"", stderr=b"boom")
    monkeypatch.setattr(extract_mod.subprocess, "run", lambda *a, **k: crashed)
    with pytest.raises(DocintError) as e:
        extract_pdf(paragraph_pdf(LONG))
    assert e.value.code == "INTERNAL"

    garbage = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"not json", stderr=b"")
    monkeypatch.setattr(extract_mod.subprocess, "run", lambda *a, **k: garbage)
    with pytest.raises(DocintError) as e:
        extract_pdf(paragraph_pdf(LONG))
    assert e.value.code == "INTERNAL"


# -- platform limit wiring -----------------------------------------------------


@pytest.mark.skipif(os.name == "posix", reason="Windows subprocess has no preexec/rlimits")
def test_windows_has_no_posix_preexec_by_design():
    # Explicit, not silent: on Windows the byte/page caps + timeout are the
    # enforced limits; no hard memory cap is claimed (see extract.py docs).
    assert _posix_preexec(Limits()) is None


@pytest.mark.skipif(os.name != "posix", reason="rlimits are POSIX-only")
def test_posix_preexec_applies_rlimits():
    assert callable(_posix_preexec(Limits()))
