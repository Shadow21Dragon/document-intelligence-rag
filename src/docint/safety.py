"""Path, identifier and input-file safety (M1).

This module is the security boundary for everything that later touches the
filesystem (ingest reads PDFs here; the store keeps data inside a workspace
resolved here). Rules:

- Document IDs and collection names are validated against strict allowlists
  before they are ever used as path components or SQL values (the legacy
  v1 bug was an unsanitised ``doc_id`` reaching ``pickle.load``).
- Input files must be regular files. Symlinks are refused unless the caller
  explicitly opts in; special files (FIFOs, devices, sockets) are refused.
- ``read_pdf`` opens with ``O_NOFOLLOW`` where available so a symlink swapped
  in after validation is not followed (TOCTOU), enforces size caps before
  reading, and requires a ``%PDF-`` header near the start of the file.
- Hostile input is never echoed back in error messages at length.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .errors import DocintError, ErrorCode

_DOC_ID_RE = re.compile(r"[0-9a-f]{16}")
_COLLECTION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


@dataclass(frozen=True)
class Limits:
    """Hard caps applied to untrusted input files."""

    max_file_bytes: int = 50 * 1024 * 1024
    max_pages: int = 2000
    extract_timeout_s: float = 30.0
    # POSIX child-process address-space cap (RLIMIT_AS) for extraction.
    # Windows has no rlimit equivalent; there the byte/page caps enforced
    # before and inside the worker are the mitigation (see extract.py).
    extract_memory_limit_bytes: int = 1024 * 1024 * 1024
    min_page_chars: int = 20
    header_window_bytes: int = 1024
    max_path_chars: int = 4096


def _invalid(message: str) -> DocintError:
    return DocintError(ErrorCode.INVALID_ARGUMENT, message)


def validate_doc_id(doc_id: object) -> str:
    """Accept only 16 lowercase hex characters (the content-hash ID form)."""
    if not isinstance(doc_id, str) or _DOC_ID_RE.fullmatch(doc_id) is None:
        raise _invalid("Invalid document id (expected 16 lowercase hex characters).")
    return doc_id


def validate_collection(name: object) -> str:
    """Accept only short names of letters, digits, dot, underscore, hyphen."""
    if not isinstance(name, str) or _COLLECTION_RE.fullmatch(name) is None:
        raise _invalid("Invalid collection name.")
    return name


_NAME_BAD_CATEGORIES = {"Cc", "Cf", "Zl", "Zp"}


def safe_name(name: object, *, max_chars: int = 200) -> str:
    """Return a display filename with control/format chars and separators
    replaced by ``?``, truncated to ``max_chars``. Never raises."""
    text = name if isinstance(name, str) else str(name)
    out = []
    for ch in text:
        if ch in "/\\" or unicodedata.category(ch) in _NAME_BAD_CATEGORIES:
            out.append("?")
        else:
            out.append(ch)
    cleaned = "".join(out).strip()
    if cleaned in {"", ".", ".."}:
        cleaned = "document"
    return cleaned[:max_chars]


def _coerce_path_str(path: object, *, what: str = "path") -> str:
    if isinstance(path, os.PathLike):
        path = os.fspath(path)
    if not isinstance(path, str) or not path or "\x00" in path:
        raise _invalid(f"Invalid {what}.")
    if len(path) > Limits().max_path_chars:
        raise _invalid(f"Invalid {what} (too long).")
    return path


def resolve_input_file(path: object, *, follow_symlinks: bool = False) -> Path:
    """Validate an input PDF path and return its canonical absolute form.

    Refuses missing files (``FILE_NOT_FOUND``), directories (``NOT_A_PDF``),
    symlinks unless ``follow_symlinks`` (``UNSAFE_PATH``), and non-regular
    files such as FIFOs/devices (``UNSAFE_PATH``).
    """
    raw = _coerce_path_str(path, what="input path")
    candidate = Path(raw).expanduser()
    try:
        lst = candidate.lstat()
    except FileNotFoundError:
        if candidate.is_symlink() and not follow_symlinks:
            raise DocintError(
                ErrorCode.UNSAFE_PATH, "Refusing to follow a symbolic link."
            ) from None
        raise DocintError(ErrorCode.FILE_NOT_FOUND, "Input file not found.") from None
    except OSError:
        raise _invalid("Invalid input path.") from None

    if stat.S_ISLNK(lst.st_mode) and not follow_symlinks:
        raise DocintError(ErrorCode.UNSAFE_PATH, "Refusing to follow a symbolic link.")

    try:
        st = candidate.stat()  # follows links; only reached when allowed / not a link
    except FileNotFoundError:
        raise DocintError(ErrorCode.FILE_NOT_FOUND, "Input file not found.") from None
    except OSError:
        raise _invalid("Invalid input path.") from None

    if stat.S_ISDIR(st.st_mode):
        raise DocintError(ErrorCode.NOT_A_PDF, "Input path is a directory, not a PDF file.")
    if not stat.S_ISREG(st.st_mode):
        raise DocintError(ErrorCode.UNSAFE_PATH, "Input path is not a regular file.")
    return candidate.resolve()


def read_pdf(path: Path, limits: Limits, *, follow_symlinks: bool = False) -> tuple[bytes, str]:
    """Read a validated PDF file TOCTOU-safely; return ``(bytes, sha256)``.

    Enforces the size cap (from ``fstat`` before reading, and while reading),
    rejects empty files, and requires a ``%PDF-`` header within the first
    ``limits.header_window_bytes`` bytes.
    """
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if not follow_symlinks:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise DocintError(
                ErrorCode.UNSAFE_PATH, "Refusing to follow a symbolic link."
            ) from None
        if exc.errno == errno.ENOENT:
            raise DocintError(ErrorCode.FILE_NOT_FOUND, "Input file not found.") from None
        raise DocintError(ErrorCode.UNSAFE_PATH, "Input file could not be opened safely.") from None

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise DocintError(ErrorCode.UNSAFE_PATH, "Input path is not a regular file.")
        if st.st_size > limits.max_file_bytes:
            raise DocintError(
                ErrorCode.FILE_TOO_LARGE,
                f"File exceeds the {limits.max_file_bytes}-byte limit.",
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > limits.max_file_bytes:
                raise DocintError(
                    ErrorCode.FILE_TOO_LARGE,
                    f"File exceeds the {limits.max_file_bytes}-byte limit.",
                )
            chunks.append(chunk)
    finally:
        os.close(fd)

    data = b"".join(chunks)
    if not data:
        raise DocintError(ErrorCode.EMPTY_PDF, "File is empty.")
    if b"%PDF-" not in data[: limits.header_window_bytes]:
        raise DocintError(
            ErrorCode.NOT_A_PDF, "File does not look like a PDF (missing %PDF- header)."
        )
    return data, hashlib.sha256(data).hexdigest()


def resolve_workspace(workspace: object = None) -> Path:
    """Resolve the workspace directory (default ``<cwd>/.docint``).

    Refuses the filesystem root and the user's home directory, NUL/long
    paths, an existing non-directory, and a final component that is a
    symbolic link.
    """
    if workspace is None:
        raw = ".docint"
    else:
        raw = _coerce_path_str(workspace, what="workspace path")

    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    # Normalise "." / ".." without resolving symlinks, so a symlinked final
    # component stays detectable below.
    candidate = Path(os.path.normpath(str(candidate)))

    if str(candidate) == candidate.anchor:
        raise DocintError(
            ErrorCode.WORKSPACE_ERROR, "Refusing to use the filesystem root as a workspace."
        )
    home = Path(os.path.normpath(str(Path.home())))
    if candidate == home:
        raise DocintError(
            ErrorCode.WORKSPACE_ERROR, "Refusing to use your home directory as a workspace."
        )
    if candidate.is_symlink():
        raise DocintError(ErrorCode.WORKSPACE_ERROR, "Refusing a symlinked workspace path.")
    if candidate.exists() and not candidate.is_dir():
        raise DocintError(
            ErrorCode.WORKSPACE_ERROR, "Workspace path exists and is not a directory."
        )
    return candidate
