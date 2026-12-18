"""PDF text extraction with cleaning and honest failure modes.

Failure policy (important for a portfolio):
- malformed / encrypted PDF  -> MalformedPDFError
- no pages / no text at all  -> EmptyDocumentError
- pages exist but contain almost no extractable text -> ScannedPDFError
  (the classic scanned-image PDF; silently indexing blanks would produce
  confident nonsense, so we refuse and tell the user OCR is needed)
"""

from __future__ import annotations

import io
import logging
import re
import unicodedata

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .models import EmptyDocumentError, MalformedPDFError, ScannedPDFError

logger = logging.getLogger(__name__)

_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st"}


def clean_text(text: str) -> str:
    """Normalise extracted PDF text: ligatures, hyphenated line breaks,
    control characters, and runs of whitespace."""
    text = unicodedata.normalize("NFKC", text)
    for lig, repl in _LIGATURES.items():
        text = text.replace(lig, repl)
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # "mainte-\nnance" -> maintenance
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_pages(pdf_bytes: bytes, min_page_chars: int = 20) -> list[str]:
    """Return cleaned text per page (1st element = page 1). Raises DocumentError."""
    if not pdf_bytes.startswith(b"%PDF"):
        raise MalformedPDFError("File does not start with %PDF header — not a PDF.")
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except (PdfReadError, ValueError, OSError) as exc:
        raise MalformedPDFError(f"Could not parse PDF: {exc}") from exc
    if reader.is_encrypted:
        raise MalformedPDFError("PDF is encrypted/password-protected; decrypt it first.")
    if len(reader.pages) == 0:
        raise EmptyDocumentError("PDF has no pages.")

    pages: list[str] = []
    total_chars = 0
    for i, page in enumerate(reader.pages):
        try:
            raw = page.extract_text() or ""
        except Exception as exc:  # noqa: BLE001 - a single bad page must not kill ingestion
            logger.warning("Text extraction failed on page %d: %s", i + 1, exc)
            raw = ""
        cleaned = clean_text(raw)
        pages.append(cleaned)
        total_chars += len(cleaned.strip())

    if total_chars == 0:
        raise EmptyDocumentError("PDF contains no extractable text on any page.")
    # Heuristic: most pages nearly empty but the file has pages => scanned images.
    thin = sum(1 for p in pages if len(p.strip()) < min_page_chars)
    if thin >= max(1, len(pages) // 2) and total_chars < min_page_chars * len(pages):
        raise ScannedPDFError(
            "PDF appears to be scanned images with little embedded text. "
            "Run OCR (e.g. Tesseract) before indexing, or upload a text-based PDF."
        )
    return pages
