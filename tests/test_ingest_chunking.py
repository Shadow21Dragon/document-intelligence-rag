import pytest

from document_rag.chunking import chunk_pages
from document_rag.models import (
    EmptyDocumentError,
    MalformedPDFError,
    ScannedPDFError,
)
from document_rag.pdf_ingest import clean_text, extract_pages


def test_clean_text_ligatures_hyphenation_whitespace():
    assert clean_text("ﬁnd  mainte-\nnance\x00") == "find maintenance"


def test_extract_pages_from_real_generated_pdf(sample_pdf):
    pages = extract_pages(sample_pdf)
    assert len(pages) == 3
    assert "three year warranty" in pages[0]


def test_malformed_and_empty_are_rejected():
    with pytest.raises(MalformedPDFError):
        extract_pages(b"this is not a pdf at all")
    with pytest.raises(MalformedPDFError):
        extract_pages(b"%PDF-1.4 garbage garbage garbage")


def test_scanned_pdf_detection(make_scanned_pdf=None):
    # A PDF whose pages contain images but (almost) no text layers.
    import io

    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.setFillColorRGB(0, 0, 0)
    c.rect(50, 50, 400, 400, fill=1)  # black "scanned page", no text
    c.showPage()
    c.rect(50, 50, 400, 400, fill=1)
    c.showPage()
    c.save()
    with pytest.raises((ScannedPDFError, EmptyDocumentError)):
        extract_pages(buf.getvalue())


def test_chunking_overlap_and_page_isolation():
    page1 = " ".join(f"w{i}" for i in range(100))
    page2 = " ".join(f"x{i}" for i in range(30))
    chunks = chunk_pages([page1, page2], "doc1", chunk_words=40, overlap_words=10)
    assert all(c.page == 1 for c in chunks if c.text.startswith("w"))
    assert all(c.page == 2 for c in chunks if c.text.startswith("x"))
    # overlap: last 10 words of chunk 0 reappear as first 10 of chunk 1
    first, second = chunks[0].text.split(), chunks[1].text.split()
    assert first[-10:] == second[:10]
    assert len(chunks[0].text.split()) == 40


def test_chunking_validation_and_empty_pages():
    assert chunk_pages(["", "  "], "d") == []
    with pytest.raises(ValueError):
        chunk_pages(["hello world"], "d", chunk_words=10, overlap_words=10)
    with pytest.raises(ValueError):
        chunk_pages(["hello world"], "d", chunk_words=0)
