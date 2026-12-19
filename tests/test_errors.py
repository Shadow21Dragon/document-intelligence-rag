"""Unit tests for docint.errors (M1 step 1)."""

import pytest

from docint.errors import DocintError, ErrorCode


def test_error_code_values_are_stable_strings():
    expected = {
        "FILE_NOT_FOUND",
        "NOT_A_PDF",
        "FILE_TOO_LARGE",
        "TOO_MANY_PAGES",
        "ENCRYPTED_PDF",
        "SCANNED_PDF",
        "EMPTY_PDF",
        "MALFORMED_PDF",
        "EXTRACTION_TIMEOUT",
        "UNSAFE_PATH",
        "UNKNOWN_DOC",
        "INVALID_ARGUMENT",
        "WORKSPACE_ERROR",
        "SCHEMA_MISMATCH",
        "DEPENDENCY_MISSING",
        "PYTHON_UNSUPPORTED",
        "FTS5_UNAVAILABLE",
        "CITATION_UNVERIFIED",
        "INTERNAL",
    }
    assert {c.value for c in ErrorCode} == expected


def test_docint_error_carries_code_message_hint_retryable():
    err = DocintError("SCANNED_PDF", "no text layer", hint="Needs OCR.", retryable=False)
    assert err.code == ErrorCode.SCANNED_PDF
    assert err.message == "no text layer"
    assert err.hint == "Needs OCR."
    assert err.retryable is False
    assert str(err) == "no text layer"


def test_to_dict_shape_with_and_without_hint():
    with_hint = DocintError(ErrorCode.EMPTY_PDF, "empty", hint="Upload a text PDF.").to_dict()
    assert with_hint == {
        "code": "EMPTY_PDF",
        "message": "empty",
        "retryable": False,
        "hint": "Upload a text PDF.",
    }
    without = DocintError(ErrorCode.INTERNAL, "boom").to_dict()
    assert without == {"code": "INTERNAL", "message": "boom", "retryable": False}
    assert "hint" not in without


def test_exit_code_categories():
    assert DocintError("INVALID_ARGUMENT", "x").exit_code == 2
    for code in ["FILE_NOT_FOUND", "NOT_A_PDF", "MALFORMED_PDF", "UNSAFE_PATH", "UNKNOWN_DOC"]:
        assert DocintError(code, "x").exit_code == 3, code
    for code in ["WORKSPACE_ERROR", "DEPENDENCY_MISSING", "FTS5_UNAVAILABLE", "SCHEMA_MISMATCH"]:
        assert DocintError(code, "x").exit_code == 4, code
    assert DocintError("INTERNAL", "x").exit_code == 5


def test_unknown_code_is_rejected():
    with pytest.raises(ValueError):
        DocintError("NOPE_NOT_A_CODE", "x")
