"""Runtime dependency metadata and pre-processing checks (M4 P1.4).

Supported here is evidence-based, not an assumption: the project syntax
has a single current baseline, and only interpreters we can execute
locally are tested. PEP 440 version parsing uses ``packaging.version``;
prerelease/development releases are intentionally outside the supported
final-release policy for pypdf.
"""

from __future__ import annotations

import sqlite3
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from packaging.version import Version

MIN_PYTHON = (3, 11)
MAX_PYTHON_EXCLUSIVE = (3, 13)
MIN_PYPDF = (7, 4, 1)
MAX_PYPDF_EXCLUSIVE = (8, 0, 0)

PACKAGING_SPEC = "packaging>=24"
PYPDF_SPEC = "pypdf>=7.4.1,<8"
_PYPDF_SPECIFIER_TEXT = ">=7.4.1,<8"


def _parse_version(version: object) -> Version | None:
    """Parse a PEP 440 version via packaging; invalid forms return None.

    Imports are lazy so lock verification/import of this metadata module
    remains standard-library-only before runtime dependencies are installed.
    """
    if not isinstance(version, str):
        return None
    try:
        from packaging.version import InvalidVersion, Version
    except ImportError:
        return None
    try:
        return Version(version)
    except InvalidVersion:
        return None


def packaging_supported(version: str) -> bool:
    """Return whether a PEP 440 packaging version satisfies packaging>=24."""
    parsed = _parse_version(version)
    if parsed is None:
        return False
    try:
        from packaging.specifiers import SpecifierSet
    except ImportError:
        return False
    return SpecifierSet(PACKAGING_SPEC.removeprefix("packaging")).contains(parsed, prereleases=True)


def runtime_metadata(py_version: tuple[int, int, int] | None = None) -> dict:
    """Runtime declaration: 3.11/3.12 are tested; pypdf 7.4.1 is baseline."""
    py = sys.version_info[:3] if py_version is None else py_version
    py_supported = MIN_PYTHON <= py[:2] < MAX_PYTHON_EXCLUSIVE

    if py_supported:
        python_detail = f"Python {py[0]}.{py[1]}.{py[2]} is supported"
    else:
        python_detail = (
            f"Python {py[0]}.{py[1]}.{py[2]} is unsupported; "
            "supported range is Python 3.11 or 3.12 (tested environments)"
        )
    return {
        "python_supported": py_supported,
        "python_detail": python_detail,
        "python_version": f"{py[0]}.{py[1]}.{py[2]}",
        "pypdf_spec": PYPDF_SPEC,
        "sqlite_fts5_required": True,
    }


def fts5_available() -> bool:
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
            return True
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def pypdf_supported(version: str) -> bool:
    """Return whether a PEP 440 pypdf version is a supported final release."""
    parsed = _parse_version(version)
    if parsed is None or parsed.is_prerelease or parsed.is_devrelease:
        return False
    try:
        from packaging.specifiers import SpecifierSet
    except ImportError:
        return False
    return SpecifierSet(_PYPDF_SPECIFIER_TEXT).contains(parsed, prereleases=True)


def dependency_status() -> dict:
    """Return stable dependency diagnostics without opening a workspace."""
    runtime = runtime_metadata()
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    add("python", runtime["python_supported"], runtime["python_detail"])

    packaging_version = None
    try:
        import packaging

        packaging_version = getattr(packaging, "__version__", "unknown")
    except ImportError:
        add(
            "packaging",
            False,
            "packaging is not installed; run: pip install 'packaging>=24'",
        )
    except Exception as exc:  # noqa: BLE001 - report broken imports as diagnostics
        add("packaging", False, f"packaging could not be imported: {type(exc).__name__}")
    else:
        if packaging_supported(str(packaging_version)):
            add("packaging", True, f"packaging {packaging_version} is supported ({PACKAGING_SPEC})")
        else:
            add(
                "packaging",
                False,
                f"packaging {packaging_version} is unsupported; required {PACKAGING_SPEC}",
            )

    pypdf_version = None
    try:
        import pypdf

        pypdf_version = getattr(pypdf, "__version__", "unknown")
    except ImportError:
        add("pypdf", False, "pypdf is not installed; run: pip install 'pypdf>=7.4.1,<8'")
    except Exception as exc:  # noqa: BLE001 - report broken imports as diagnostics
        add("pypdf", False, f"pypdf could not be imported: {type(exc).__name__}")
    else:
        if pypdf_supported(str(pypdf_version)):
            add("pypdf", True, f"pypdf {pypdf_version} is supported ({PYPDF_SPEC})")
        else:
            add(
                "pypdf",
                False,
                f"pypdf {pypdf_version} is unsupported; required {PYPDF_SPEC}",
            )

    fts5 = fts5_available()
    add(
        "fts5",
        fts5,
        "SQLite FTS5 available"
        if fts5
        else "SQLite FTS5 unavailable; use a Python/SQLite build with FTS5",
    )
    add("sqlite", True, sqlite3.sqlite_version)

    return {
        "ok": all(c["ok"] for c in checks),
        "python_supported": runtime["python_supported"],
        "python_version": runtime["python_version"],
        "packaging_version": packaging_version,
        "packaging_supported": packaging_version is not None
        and packaging_supported(str(packaging_version)),
        "packaging_spec": PACKAGING_SPEC,
        "pypdf_version": pypdf_version,
        "pypdf_supported": pypdf_version is not None and pypdf_supported(str(pypdf_version)),
        "pypdf_spec": PYPDF_SPEC,
        "fts5_available": fts5,
        "sqlite_version": sqlite3.sqlite_version,
        "checks": checks,
    }
