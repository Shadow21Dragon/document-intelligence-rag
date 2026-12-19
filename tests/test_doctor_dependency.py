"""P1.4 runtime dependency diagnostic tests."""

import builtins

import pytest

from docint import runtime
from docint.errors import DocintError
from docint.extract import extract_pdf
from docint.safety import Limits


def test_runtime_metadata_is_evidence_based():
    meta = runtime.runtime_metadata()
    assert meta["python_supported"] is sys_tested_311_or_312()
    assert meta["pypdf_spec"] == "pypdf>=7.4.1,<8"
    assert meta["sqlite_fts5_required"] is True


def test_packaging_version_range_uses_pep440():
    assert runtime.packaging_supported("24") is True
    assert runtime.packaging_supported("26.4") is True
    assert runtime.packaging_supported("23.2") is False
    assert runtime.packaging_supported(" 26.4 ") is True
    assert runtime.packaging_supported("26.4rc1") is True
    assert runtime.packaging_supported("26.4.dev1") is True
    assert runtime.packaging_supported("24.0+vendor.1") is True
    assert runtime.packaging_supported("26.4+...") is False
    assert runtime.packaging_supported("24.0rc1") is False
    # PEP 440 epochs sort above non-zero epochs: 1!23.2 > 24.
    assert runtime.packaging_supported("1!23.2") is True
    assert runtime.packaging_supported("x!26.4") is False
    assert runtime.packaging_supported("bad") is False
    assert runtime.packaging_supported("") is False


def test_dependency_status_missing_packaging(monkeypatch):
    real_import = builtins.__import__

    def missing(name, *args, **kwargs):
        if name == "packaging" or name.startswith("packaging."):
            raise ImportError("packaging deliberately missing")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", missing)
    status = runtime.dependency_status()
    check = next(c for c in status["checks"] if c["name"] == "packaging")
    assert status["ok"] is False
    assert status["packaging_version"] is None
    assert check["ok"] is False
    assert "pip install" in check["detail"]
    assert runtime.pypdf_supported("7.4.1") is False


def sys_tested_311_or_312():
    import sys

    return sys.version_info[:2] in {(3, 11), (3, 12)}


def test_pypdf_version_range_accepts_exact_and_rejects_old_new():
    assert runtime.pypdf_supported("7.4.1") is True
    assert runtime.pypdf_supported("7.9.2") is True
    assert runtime.pypdf_supported("7.4.1-1") is True
    assert runtime.pypdf_supported("7.4.1.post1") is True
    assert runtime.pypdf_supported("7.4.1.post1+vendor.1") is True
    assert runtime.pypdf_supported("7.4.1+vendor.1") is True
    assert runtime.pypdf_supported(" 7.4.1 ") is True
    assert runtime.pypdf_supported("v7.4.1") is True
    assert runtime.pypdf_supported("7.4.1rc1") is False
    assert runtime.pypdf_supported("7.5.0rc1") is False
    assert runtime.pypdf_supported("7.4.1.dev1") is False
    assert runtime.pypdf_supported("7.5.0.post1.dev1") is False
    assert runtime.pypdf_supported("7.4") is False
    assert runtime.pypdf_supported("6.9.9") is False
    assert runtime.pypdf_supported("8.0.0") is False
    assert runtime.pypdf_supported("1!7.4.1") is False
    assert runtime.pypdf_supported("7.4.1+...") is False
    assert runtime.pypdf_supported("7.4.1+vendor..1") is False
    assert runtime.pypdf_supported("7.4.1.post") is True
    assert runtime.pypdf_supported("unknown") is False
    assert runtime.pypdf_supported("") is False


def test_dependency_status_missing_pypdf(monkeypatch):
    real_import = builtins.__import__

    def missing(name, *args, **kwargs):
        if name == "pypdf" or name.startswith("pypdf."):
            raise ImportError("pypdf deliberately missing")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", missing)
    status = runtime.dependency_status()
    check = next(c for c in status["checks"] if c["name"] == "pypdf")
    assert status["ok"] is False
    assert status["pypdf_version"] is None
    assert check["ok"] is False
    assert "pip install" in check["detail"]


def test_dependency_status_incompatible_pypdf(monkeypatch):
    real_import = builtins.__import__

    def incompatible(name, *args, **kwargs):
        if name == "pypdf" or name.startswith("pypdf."):
            return type("FakePypdf", (), {"__version__": "6.9.9"})
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", incompatible)
    status = runtime.dependency_status()
    check = next(c for c in status["checks"] if c["name"] == "pypdf")
    assert status["ok"] is False
    assert status["pypdf_supported"] is False
    assert "unsupported" in check["detail"]
    assert "pypdf>=7.4.1,<8" in check["detail"]


def test_dependency_status_missing_fts5(monkeypatch):
    monkeypatch.setattr(runtime, "fts5_available", lambda: False)
    status = runtime.dependency_status()
    check = next(c for c in status["checks"] if c["name"] == "fts5")
    assert status["ok"] is False
    assert status["fts5_available"] is False
    assert check["ok"] is False
    assert "FTS5 unavailable" in check["detail"]


def test_extract_preflights_dependency_before_pdf_bytes(monkeypatch):
    monkeypatch.setattr(
        "docint.extract.dependency_status",
        lambda: {
            "checks": [{"name": "pypdf", "ok": False, "detail": "pypdf missing"}],
            "ok": False,
        },
    )
    with pytest.raises(DocintError) as exc:
        extract_pdf(b"%PDF-1.4", Limits())
    assert exc.value.code == "DEPENDENCY_MISSING"


def test_extract_preflights_unsupported_python_before_pdf_bytes(monkeypatch):
    monkeypatch.setattr(
        "docint.extract.dependency_status",
        lambda: {
            "checks": [
                {
                    "name": "python",
                    "ok": False,
                    "detail": "Python 3.10 unsupported",
                }
            ],
            "ok": False,
        },
    )
    with pytest.raises(DocintError) as exc:
        extract_pdf(b"%PDF-1.4", Limits())
    assert exc.value.code == "PYTHON_UNSUPPORTED"


def test_extract_preflights_missing_fts5_before_pdf_bytes(monkeypatch):
    monkeypatch.setattr(
        "docint.extract.dependency_status",
        lambda: {
            "checks": [{"name": "fts5", "ok": False, "detail": "FTS5 unavailable"}],
            "ok": False,
        },
    )
    with pytest.raises(DocintError) as exc:
        extract_pdf(b"%PDF-1.4", Limits())
    assert exc.value.code == "FTS5_UNAVAILABLE"


def test_unsupported_python_error_is_stable():
    meta = runtime.runtime_metadata((3, 10, 0))
    assert meta["python_supported"] is False
    assert "supported range is Python 3.11 or 3.12" in meta["python_detail"]
