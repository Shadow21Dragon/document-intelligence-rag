"""PDF text extraction in an isolated child process (M1 step 2).

Parent/child split
------------------
The parent validates the input size, spawns the worker, enforces the
timeout, and strictly validates the worker's JSON result before trusting
it. The worker (``python -m docint.extract``) receives the PDF bytes as
base64 inside a JSON payload on stdin and replies with JSON on stdout.
No pickle crosses the boundary in either direction — the only
serialisation is JSON + base64.

This is the only ``docint`` module permitted to import ``subprocess``,
and only to run ``subprocess.run`` with an argv list (never ``shell=True``,
never a string command). The M1 security AST test encodes exactly that
allowlist rather than banning the module outright.

Resource limits
---------------
- All platforms: input byte cap checked by the parent before spawning;
  page cap checked inside the worker before any text is extracted;
  ``subprocess.run(timeout=...)`` kills the worker on timeout.
- POSIX: an additional ``preexec_fn`` sets ``RLIMIT_CPU`` and
  ``RLIMIT_AS`` from ``Limits``.
- Windows: stdlib ``subprocess`` has no rlimit/preexec equivalent (hard
  memory caps would need Job Objects via ctypes). On Windows the byte
  and page caps plus the timeout are the enforced limits; a hard memory
  cap is NOT claimed. This path is exercised by the real tests on
  Windows, while the POSIX rlimit path is only testable on POSIX.

Failure policy (ported from the preserved legacy extractor, with distinct
codes): malformed -> ``MALFORMED_PDF``; encrypted -> ``ENCRYPTED_PDF``;
no pages / no text at all -> ``EMPTY_PDF``; pages present but (almost) no
embedded text -> ``SCANNED_PDF`` (refuse rather than index blanks).
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .errors import DocintError, ErrorCode
from .runtime import dependency_status
from .safety import Limits

_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st"}


def clean_text(text: str) -> str:
    """Normalise extracted PDF text: ligatures, hyphenated line breaks,
    control characters, and runs of whitespace. (Legacy-parity port.)"""
    text = unicodedata.normalize("NFKC", text)
    for lig, repl in _LIGATURES.items():
        text = text.replace(lig, repl)
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # "mainte-\nnance" -> maintenance
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


@dataclass(frozen=True)
class ExtractedDocument:
    pages: tuple[str, ...]  # cleaned text per page; index 0 = page 1
    page_labels: tuple[str, ...]  # PDF page labels, falling back to "1".."N"
    empty_pages: tuple[int, ...]  # 1-based page numbers with no text

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def total_chars(self) -> int:
        return sum(len(p) for p in self.pages)


def _internal(message: str) -> DocintError:
    return DocintError(ErrorCode.INTERNAL, message)


def _extract_in_process(data: bytes, max_pages: int, min_page_chars: int) -> dict:
    """Run extraction in this (worker) process; return the success payload."""
    if not data.startswith(b"%PDF"):
        raise DocintError(ErrorCode.MALFORMED_PDF, "File does not start with a %PDF header.")
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError:
        raise DocintError(
            ErrorCode.DEPENDENCY_MISSING,
            "pypdf is not installed.",
            hint="Run: pip install 'packaging>=24' 'pypdf>=7.4.1,<8'",
        ) from None
    try:
        reader = PdfReader(io.BytesIO(data))
    except (PdfReadError, ValueError, OSError) as exc:
        raise DocintError(ErrorCode.MALFORMED_PDF, f"Could not parse PDF: {exc}") from None
    if reader.is_encrypted:
        raise DocintError(
            ErrorCode.ENCRYPTED_PDF,
            "PDF is encrypted/password-protected.",
            hint="Decrypt the PDF first, then ingest again.",
        )
    page_count = len(reader.pages)
    if page_count == 0:
        raise DocintError(ErrorCode.EMPTY_PDF, "PDF has no pages.")
    if page_count > max_pages:
        raise DocintError(
            ErrorCode.TOO_MANY_PAGES,
            f"PDF has {page_count} pages (limit {max_pages}).",
        )

    try:
        labels = [str(label) for label in reader.page_labels]
    except Exception:  # noqa: BLE001 - labels are cosmetic; fall back to numbers
        labels = []
    if len(labels) != page_count:
        labels = [str(i) for i in range(1, page_count + 1)]

    pages: list[str] = []
    total_chars = 0
    for page in reader.pages:
        try:
            raw = page.extract_text() or ""
        except Exception:  # noqa: BLE001 - one bad page must not kill ingestion
            raw = ""
        cleaned = clean_text(raw)
        pages.append(cleaned)
        total_chars += len(cleaned.strip())

    if total_chars == 0:
        raise DocintError(ErrorCode.EMPTY_PDF, "PDF contains no extractable text on any page.")
    thin = sum(1 for p in pages if len(p.strip()) < min_page_chars)
    if thin >= max(1, len(pages) // 2) and total_chars < min_page_chars * len(pages):
        raise DocintError(
            ErrorCode.SCANNED_PDF,
            "PDF appears to be scanned images with little embedded text.",
            hint="Needs OCR; none is available locally.",
        )
    return {
        "pages": pages,
        "page_labels": labels,
        "empty_pages": [i + 1 for i, p in enumerate(pages) if not p.strip()],
    }


def _posix_preexec(limits: Limits):
    """Return a preexec_fn applying rlimits on POSIX, else None (Windows)."""
    if os.name != "posix":
        return None

    def _apply() -> None:
        import resource

        cpu_seconds = int(limits.extract_timeout_s) + 5
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        mem = limits.extract_memory_limit_bytes
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))

    return _apply


def _run_worker(data: bytes, limits: Limits) -> ExtractedDocument:
    payload = json.dumps(
        {
            "data_b64": base64.b64encode(data).decode("ascii"),
            "max_pages": limits.max_pages,
            "min_page_chars": limits.min_page_chars,
        }
    ).encode("utf-8")
    env = dict(os.environ)
    src_root = str(Path(__file__).resolve().parents[1])
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src_root + (os.pathsep + existing if existing else "")
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "docint.extract"],
            check=False,
            input=payload,
            capture_output=True,
            timeout=limits.extract_timeout_s,
            env=env,
            preexec_fn=_posix_preexec(limits),
        )
    except subprocess.TimeoutExpired:
        raise DocintError(
            ErrorCode.EXTRACTION_TIMEOUT,
            f"Extraction exceeded {limits.extract_timeout_s:g} seconds.",
            hint="The PDF may be malformed or pathological; try a smaller file.",
            retryable=True,
        ) from None
    except OSError:
        raise _internal("Extraction worker could not be started.") from None

    if proc.returncode != 0:
        raise _internal("Extraction worker failed unexpectedly.")
    try:
        result = json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _internal("Extraction worker returned invalid output.") from None
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise _internal("Extraction worker returned invalid output.")

    if not result["ok"]:
        try:
            code = ErrorCode(str(result.get("code", "")))
        except ValueError:
            raise _internal("Extraction worker returned an unknown error.") from None
        message = str(result.get("message") or code.value)[:500]
        raise DocintError(code, message)

    pages = result.get("pages")
    labels = result.get("page_labels")
    empty_pages = result.get("empty_pages")
    valid = (
        isinstance(pages, list)
        and all(isinstance(p, str) for p in pages)
        and isinstance(labels, list)
        and all(isinstance(label, str) for label in labels)
        and len(labels) == len(pages)
        and isinstance(empty_pages, list)
        and all(isinstance(n, int) and not isinstance(n, bool) for n in empty_pages)
    )
    if not valid:
        raise _internal("Extraction worker returned invalid output.")
    return ExtractedDocument(
        pages=tuple(pages), page_labels=tuple(labels), empty_pages=tuple(empty_pages)
    )


def extract_pdf(data: bytes, limits: Limits | None = None) -> ExtractedDocument:
    """Extract cleaned per-page text from PDF bytes via the isolated worker.

    The parent enforces the byte cap before spawning; the worker enforces
    the page cap and the scanned/empty/encrypted/malformed policy.
    """
    dependency = dependency_status()
    failed_dependency = next((c for c in dependency["checks"] if not c["ok"]), None)
    if failed_dependency is not None:
        if failed_dependency["name"] == "python":
            code = getattr(ErrorCode, "PYTHON_UNSUPPORTED", ErrorCode.DEPENDENCY_MISSING)
        elif failed_dependency["name"] == "fts5":
            code = ErrorCode.FTS5_UNAVAILABLE
        else:
            code = ErrorCode.DEPENDENCY_MISSING
        raise DocintError(code, failed_dependency["detail"])

    limits = limits or Limits()
    if not isinstance(data, (bytes, bytearray)):
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "PDF data must be bytes.")
    data = bytes(data)
    if not data:
        raise DocintError(ErrorCode.EMPTY_PDF, "File is empty.")
    if len(data) > limits.max_file_bytes:
        raise DocintError(
            ErrorCode.FILE_TOO_LARGE, f"File exceeds the {limits.max_file_bytes}-byte limit."
        )
    return _run_worker(data, limits)


def _child_main() -> int:
    raw = sys.stdin.buffer.read()
    try:
        request = json.loads(raw.decode("utf-8"))
        data = base64.b64decode(request["data_b64"], validate=True)
        result = _extract_in_process(
            data, int(request["max_pages"]), int(request["min_page_chars"])
        )
        payload: dict = {"ok": True, **result}
    except DocintError as exc:
        payload = {"ok": False, "code": exc.code.value, "message": exc.message}
    except Exception:  # noqa: BLE001 - never leak a traceback-shaped payload
        payload = {"ok": False, "code": "INTERNAL", "message": "Extraction worker failed."}
    sys.stdout.write(json.dumps(payload))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(_child_main())
