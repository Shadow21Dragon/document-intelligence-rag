"""P1.5 dependency-lock consistency and clean-install declarations."""

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import verify_lock as lock_verifier

verify_lock = lock_verifier.verify_lock


def test_installed_pypdf_matches_locked_exact_version():
    import pypdf

    assert getattr(pypdf, "__version__", "unknown") == "7.4.1"


def test_installed_packaging_matches_locked_exact_version():
    from importlib.metadata import version

    assert version("packaging") == "26.4"


def test_current_lock_is_consistent():
    result = verify_lock()
    assert result["ok"] is True, result["errors"]
    assert result["python_supported"] == ["3.11", "3.12"]
    assert result["pypdf_exact"] == "7.4.1"
    assert result["pypdf_range"] == "pypdf>=7.4.1,<8"
    assert result["packaging_exact"] == "26.4"
    assert result["packaging_range"] == "packaging>=24"
    assert result["require_fts5"] is True


def test_lock_rejects_wrong_schema():
    lock = json.loads((REPO / "dependency-lock.json").read_text())
    lock["schema"] = "wrong"
    result = verify_lock(lock)
    assert result["ok"] is False
    assert any("schema" in e for e in result["errors"])


def test_lock_rejects_python_matrix_drift():
    lock = json.loads((REPO / "dependency-lock.json").read_text())
    lock["python"]["supported"] = ["3.10", "3.11", "3.12", "3.13"]
    result = verify_lock(lock)
    assert result["ok"] is False
    assert any("Python matrix" in e for e in result["errors"])


def test_lock_rejects_pypdf_drift():
    lock = json.loads((REPO / "dependency-lock.json").read_text())
    lock["runtime"]["pypdf"]["exact"] = "8.0.0"
    lock["runtime"]["pypdf"]["declared_range"] = "pypdf>=8,<9"
    result = verify_lock(lock)
    assert result["ok"] is False
    assert any("pypdf" in e for e in result["errors"])


def test_lock_rejects_packaging_drift():
    lock = json.loads((REPO / "dependency-lock.json").read_text())
    lock["runtime"]["packaging"]["exact"] = "20.0"
    lock["runtime"]["packaging"]["declared_range"] = "packaging>=20"
    result = verify_lock(lock)
    assert result["ok"] is False
    assert any("packaging" in e for e in result["errors"])


def test_lock_rejects_missing_fts5_requirement():
    lock = json.loads((REPO / "dependency-lock.json").read_text())
    lock["runtime"]["sqlite"]["require_fts5"] = False
    result = verify_lock(lock)
    assert result["ok"] is False
    assert any("FTS5" in e for e in result["errors"])


def test_lock_detects_added_runtime_dependency_in_toml(tmp_path, monkeypatch):
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    pyproject = pyproject.replace('"pypdf>=7.4.1,<8",', '"pypdf>=7.4.1,<8",\n    "requests>=2",')
    path = tmp_path / "pyproject.toml"
    path.write_text(pyproject, encoding="utf-8")
    monkeypatch.setattr(lock_verifier, "PYPROJECT", path)
    result = verify_lock()
    assert result["ok"] is False
    assert any("runtime dependency drift" in e for e in result["errors"])


def test_lock_detects_legacy_dependency_moved_into_runtime(tmp_path, monkeypatch):
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    pyproject = pyproject.replace('"pypdf>=7.4.1,<8",', '"pypdf>=7.4.1,<8",\n    "fastapi>=0.110",')
    path = tmp_path / "pyproject.toml"
    path.write_text(pyproject, encoding="utf-8")
    monkeypatch.setattr(lock_verifier, "PYPROJECT", path)
    result = verify_lock()
    assert result["ok"] is False
    assert any("runtime dependency drift" in e for e in result["errors"])


def test_lock_detects_ci_install_pin_drift(tmp_path, monkeypatch):
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    workflow = workflow.replace('"pypdf==7.4.1"', '"pypdf==7.4.2"')
    path = tmp_path / "ci.yml"
    path.write_text(workflow, encoding="utf-8")
    monkeypatch.setattr(lock_verifier, "CI_WORKFLOW", path)
    result = verify_lock()
    assert result["ok"] is False
    assert any("CI runtime install pin" in e for e in result["errors"])


def test_lock_detects_optional_and_build_dependency_drift(tmp_path, monkeypatch):
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    pyproject = pyproject.replace('requires = ["setuptools>=68"]', 'requires = ["setuptools>=69"]')
    path = tmp_path / "pyproject.toml"
    path.write_text(pyproject, encoding="utf-8")
    monkeypatch.setattr(lock_verifier, "PYPROJECT", path)
    result = verify_lock()
    assert result["ok"] is False
    assert any("build-system dependency drift" in e for e in result["errors"])


def test_pyproject_and_lock_dependencies_are_distinguished():
    text = (REPO / "pyproject.toml").read_text()
    lock = json.loads((REPO / "dependency-lock.json").read_text())
    assert '"pypdf>=7.4.1,<8"' in text
    assert 'requires-python = ">=3.11,<3.13"' in text
    assert "fastapi>=0.110" in lock["development"]["legacy_only"]
    assert "pypdf" not in lock["development"]["legacy_only"]
