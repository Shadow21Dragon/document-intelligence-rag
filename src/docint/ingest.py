"""Batch ingestion orchestration (M1 step 3).

Per file: ``safety.resolve_input_file`` -> ``safety.read_pdf`` (TOCTOU-safe
read + size cap + header check) -> ``extract.extract_pdf`` (isolated
worker) -> ``chunk.chunk_pages`` -> ``store.Workspace.add_document``
(content-hash ID, atomic). Ingestion is per-file fault-isolated: one bad
file produces an ``error`` entry and the batch continues. No network, no
writes outside the workspace, no pickle.
"""

from __future__ import annotations

from pathlib import Path

from .chunk import chunk_pages
from .errors import DocintError, ErrorCode
from .extract import extract_pdf
from .safety import Limits, read_pdf, resolve_input_file, safe_name, validate_collection
from .store import Workspace


def ingest_paths(
    workspace: Workspace,
    paths: list[str | Path],
    collection: str = "default",
    limits: Limits | None = None,
    *,
    follow_symlinks: bool = False,
) -> list[dict]:
    """Ingest each path into ``collection``; return one result dict per path.

    Success: ``{"path", "status": "indexed"|"duplicate", "doc_id", "name",
    "sha256", "pages", "chunks", "collection", "empty_pages"}``.
    Failure: ``{"path", "status": "error", "code", "message"}``.
    An invalid collection or an empty batch is a whole-call
    ``INVALID_ARGUMENT`` error instead.
    """
    validate_collection(collection)
    if not paths:
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "No input paths given.")
    limits = limits or Limits()

    results: list[dict] = []
    for raw_path in paths:
        display = safe_name(Path(str(raw_path)).name or "document.pdf")
        try:
            resolved = resolve_input_file(raw_path, follow_symlinks=follow_symlinks)
            data, sha256 = read_pdf(resolved, limits, follow_symlinks=follow_symlinks)
            extracted = extract_pdf(data, limits)
            doc_id = sha256[:16]
            chunks = chunk_pages(list(extracted.pages), doc_id)
            if not chunks:
                raise DocintError(
                    ErrorCode.EMPTY_PDF, "No text chunks could be built from this PDF."
                )
            created = workspace.add_document(
                doc_id=doc_id,
                name=display,
                sha256=sha256,
                size_bytes=len(data),
                pages=[
                    (i + 1, label, text)
                    for i, (label, text) in enumerate(
                        zip(extracted.page_labels, extracted.pages, strict=True)
                    )
                ],
                chunks=chunks,
                collection=collection,
                warnings=[f"empty page {n}" for n in extracted.empty_pages],
            )
            results.append(
                {
                    "path": display,
                    "status": "indexed" if created else "duplicate",
                    "doc_id": doc_id,
                    "name": display,
                    "sha256": sha256,
                    "pages": extracted.page_count,
                    "chunks": len(chunks),
                    "collection": collection,
                    "empty_pages": list(extracted.empty_pages),
                }
            )
        except DocintError as exc:
            results.append(
                {"path": display, "status": "error", "code": exc.code.value, "message": exc.message}
            )
        except Exception:  # noqa: BLE001 - one bad file must not abort the batch
            results.append(
                {
                    "path": display,
                    "status": "error",
                    "code": "INTERNAL",
                    "message": "Unexpected ingestion failure for this file.",
                }
            )
    return results
