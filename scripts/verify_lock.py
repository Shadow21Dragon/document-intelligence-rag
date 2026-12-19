#!/usr/bin/env python3
"""Dependency-lock consistency verifier (M4 P1.5).

Uses only the Python standard library. It verifies that:
- project Python/packaging/pypdf declarations agree with dependency-lock.json;
- the lock exact dependency versions lie inside the project ranges;
- runtime.lock and P1.4 runtime metadata agree;
- no legacy-only dependencies are silently placed in the runtime group.

This is a consistency check, not a cryptographic claim. There are no
package hashes in this lock: use pip's --require-hashes only if your
platform-specific wheel metadata and indexes are fixed separately.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import tomllib

REPO = Path(__file__).resolve().parents[1]
LOCK = REPO / "dependency-lock.json"
PYPROJECT = REPO / "pyproject.toml"
CI_WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"


def _load_lock() -> dict:
    try:
        return json.loads(LOCK.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"lockfile missing: {LOCK}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"lockfile is invalid JSON: {exc}")


def verify_lock(lock: dict | None = None) -> dict:
    lock = _load_lock() if lock is None else lock
    errors: list[str] = []

    if lock.get("schema") != "document-intelligence-rag/dependency-lock/1":
        errors.append("unsupported lockfile schema")

    python = lock.get("python", {})
    supported = python.get("supported")
    if supported != ["3.11", "3.12"]:
        errors.append("lockfile Python matrix drift: expected ['3.11', '3.12']")

    runtime = lock.get("runtime", {})
    pypdf = runtime.get("pypdf", {})
    exact = pypdf.get("exact")
    declared_range = pypdf.get("declared_range")
    if exact != "7.4.1":
        errors.append("lockfile pypdf exact version drift: expected 7.4.1")
    if declared_range != "pypdf>=7.4.1,<8":
        errors.append("lockfile pypdf range drift: expected pypdf>=7.4.1,<8")
    packaging = runtime.get("packaging", {})
    packaging_exact = packaging.get("exact")
    packaging_range = packaging.get("declared_range")
    if packaging_exact != "26.4":
        errors.append("lockfile packaging exact version drift: expected 26.4")
    if packaging_range != "packaging>=24":
        errors.append("lockfile packaging range drift: expected packaging>=24")

    sys.path.insert(0, str(REPO / "src"))
    try:
        from docint.runtime import (
            MAX_PYPDF_EXCLUSIVE,
            MIN_PYPDF,
            PACKAGING_SPEC,
            PYPDF_SPEC,
        )
    except ImportError as exc:
        errors.append(f"cannot import P1.4 runtime metadata: {type(exc).__name__}")
    else:
        if PYPDF_SPEC != declared_range:
            errors.append("runtime metadata pypdf range differs from lockfile")
        if PACKAGING_SPEC != packaging_range:
            errors.append("runtime metadata packaging range differs from lockfile")
        try:
            exact_parts = tuple(int(x) for x in exact.split("."))
        except (AttributeError, TypeError, ValueError):
            errors.append("lockfile exact pypdf version is malformed")
        else:
            if not (MIN_PYPDF <= exact_parts < MAX_PYPDF_EXCLUSIVE):
                errors.append("locked pypdf is outside P1.4 supported range")
        try:
            packaging_parts = tuple(int(x) for x in packaging_exact.split("."))
        except (AttributeError, TypeError, ValueError):
            errors.append("lockfile exact packaging version is malformed")
        else:
            if packaging_parts < (24,):
                errors.append("locked packaging is outside the declared supported range")

    try:
        project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    except FileNotFoundError:
        errors.append("pyproject.toml missing")
        project = {}
    except (tomllib.TOMLDecodeError, OSError) as exc:
        errors.append(f"pyproject.toml is invalid: {type(exc).__name__}")
        project = {}

    project_meta = project.get("project", {})
    requires_python = project_meta.get("requires-python")
    if requires_python != ">=3.11,<3.13":
        errors.append("pyproject Python compatibility drift")

    project_runtime = project_meta.get("dependencies", [])
    locked_runtime = runtime.get("requirements", [])
    if not isinstance(project_runtime, list) or not isinstance(locked_runtime, list):
        errors.append("runtime dependency declarations must be arrays")
    elif project_runtime != locked_runtime:
        errors.append(
            "runtime dependency drift: pyproject runtime dependencies do not exactly match the lock"
        )

    if declared_range and project_runtime.count(declared_range) != 1:
        errors.append("pyproject must declare exactly one matching pypdf runtime requirement")
    if (
        isinstance(project_runtime, list)
        and packaging_range
        and project_runtime.count(packaging_range) != 1
    ):
        errors.append("pyproject must declare exactly one matching packaging runtime requirement")

    project_optional = project_meta.get("optional-dependencies", {})
    development = lock.get("development", {})
    locked_dev = development.get("test", []) + development.get("legacy_only", [])
    if sorted(project_optional.get("dev", [])) != sorted(locked_dev):
        errors.append("development dependency drift between pyproject and lock")
    locked_extras = development.get("optional_extras", {})
    project_extras = {k: v for k, v in project_optional.items() if k != "dev"}
    if project_extras != locked_extras:
        errors.append("optional dependency extras drift between pyproject and lock")

    build_requires = project.get("build-system", {}).get("requires", [])
    if sorted(build_requires) != sorted(lock.get("build_system", [])):
        errors.append("build-system dependency drift between pyproject and lock")

    sqlite = runtime.get("sqlite", {})
    if sqlite.get("require_fts5") is not True:
        errors.append("lockfile does not require SQLite FTS5")

    # Ensure CI installs the exact runtime resolution recorded by the lock.
    try:
        workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    except OSError:
        errors.append("CI workflow missing/unreadable")
    else:
        for dep_name, dep_exact in (("pypdf", exact), ("packaging", packaging_exact)):
            install_pin = f'"{dep_name}=={dep_exact}"'
            if not isinstance(dep_exact, str) or install_pin not in workflow:
                errors.append(
                    f"CI runtime install pin for {dep_name} does not match the dependency lock"
                )
        if "ubuntu-latest" not in workflow or "windows-latest" not in workflow:
            errors.append("CI OS matrix must include Ubuntu and Windows")
        for version in supported or []:
            if f'"{version}"' not in workflow:
                errors.append(f"CI Python matrix is missing {version}")

    return {
        "ok": not errors,
        "lockfile": str(LOCK),
        "schema": lock.get("schema"),
        "python_supported": supported,
        "pypdf_exact": exact,
        "pypdf_range": declared_range,
        "packaging_exact": packaging_exact,
        "packaging_range": packaging_range,
        "runtime_dependencies": project_runtime,
        "require_fts5": runtime.get("sqlite", {}).get("require_fts5"),
        "errors": errors,
    }


def main() -> int:
    try:
        result = verify_lock()
    except ValueError as exc:
        print(json.dumps({"ok": False, "errors": [str(exc)]}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
