"""Error codes and the exception type behind the JSON CLI envelope (M1).

Every user-facing failure is a DocintError carrying a stable machine-readable
``code``. The CLI (later milestone) maps these to a JSON error object and a
process exit code; nothing in this module performs I/O.
"""

from __future__ import annotations

from enum import Enum


class ErrorCode(str, Enum):
    """Stable machine-readable error codes (str Enum for Python 3.10 compat)."""

    FILE_NOT_FOUND = "FILE_NOT_FOUND"
    NOT_A_PDF = "NOT_A_PDF"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    TOO_MANY_PAGES = "TOO_MANY_PAGES"
    ENCRYPTED_PDF = "ENCRYPTED_PDF"
    SCANNED_PDF = "SCANNED_PDF"
    EMPTY_PDF = "EMPTY_PDF"
    MALFORMED_PDF = "MALFORMED_PDF"
    EXTRACTION_TIMEOUT = "EXTRACTION_TIMEOUT"
    UNSAFE_PATH = "UNSAFE_PATH"
    UNKNOWN_DOC = "UNKNOWN_DOC"
    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    WORKSPACE_ERROR = "WORKSPACE_ERROR"
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"
    DEPENDENCY_MISSING = "DEPENDENCY_MISSING"
    PYTHON_UNSUPPORTED = "PYTHON_UNSUPPORTED"
    FTS5_UNAVAILABLE = "FTS5_UNAVAILABLE"
    CITATION_UNVERIFIED = "CITATION_UNVERIFIED"
    INTERNAL = "INTERNAL"


# Exit-code categories: 2 = bad arguments, 3 = data/user error,
# 4 = environment, 5 = internal. (0 = ok is emitted by the CLI itself.)
_EXIT_CODE: dict[ErrorCode, int] = {
    ErrorCode.INVALID_ARGUMENT: 2,
    ErrorCode.FILE_NOT_FOUND: 3,
    ErrorCode.NOT_A_PDF: 3,
    ErrorCode.FILE_TOO_LARGE: 3,
    ErrorCode.TOO_MANY_PAGES: 3,
    ErrorCode.ENCRYPTED_PDF: 3,
    ErrorCode.SCANNED_PDF: 3,
    ErrorCode.EMPTY_PDF: 3,
    ErrorCode.MALFORMED_PDF: 3,
    ErrorCode.EXTRACTION_TIMEOUT: 3,
    ErrorCode.UNSAFE_PATH: 3,
    ErrorCode.UNKNOWN_DOC: 3,
    ErrorCode.CITATION_UNVERIFIED: 3,
    ErrorCode.SCHEMA_MISMATCH: 4,
    ErrorCode.WORKSPACE_ERROR: 4,
    ErrorCode.DEPENDENCY_MISSING: 4,
    ErrorCode.PYTHON_UNSUPPORTED: 4,
    ErrorCode.FTS5_UNAVAILABLE: 4,
    ErrorCode.INTERNAL: 5,
}


class DocintError(Exception):
    """A user-facing failure with a stable code and an actionable hint."""

    def __init__(
        self,
        code: ErrorCode | str,
        message: str,
        *,
        hint: str | None = None,
        retryable: bool = False,
    ) -> None:
        self.code = ErrorCode(code)
        self.message = message
        self.hint = hint
        self.retryable = retryable
        super().__init__(message)

    @property
    def exit_code(self) -> int:
        return _EXIT_CODE[self.code]

    def to_dict(self) -> dict:
        """The ``error`` object of the JSON envelope."""
        result: dict = {
            "code": self.code.value,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.hint:
            result["hint"] = self.hint
        return result
