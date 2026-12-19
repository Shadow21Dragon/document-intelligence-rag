"""Shared test helpers: PDF builders and a subprocess CLI runner.

Recovered from Claude's M1 transcript. ``run_cli`` targets
``python -m docint`` and will become exercisable once the CLI milestone
lands; security/store tests use the other helpers now.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from docint.doctor import sample_pdf_bytes

SRC = Path(__file__).resolve().parents[1] / "src"
GOOD_ID = "1a628c873da4a001"


def pdf(*pages: str) -> bytes:
    return sample_pdf_bytes(list(pages))


def write_pdf(path: Path, *pages: str) -> Path:
    path.write_bytes(pdf(*pages))
    return path


def run_cli(args: list[str], cwd: Path, timeout: int = 120) -> tuple[int, dict, str, str]:
    """Run `python -m docint ...`; return (exit_code, parsed_stdout_json, raw_stdout, stderr)."""
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.run(
        [sys.executable, "-m", "docint", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        encoding="utf-8",
        check=False,
    )
    try:
        parsed = json.loads(proc.stdout)
    except ValueError:
        parsed = {}
    return proc.returncode, parsed, proc.stdout, proc.stderr


def tree_snapshot(root: Path) -> dict[str, int]:
    """Map of relative path -> size for every file under root (for 'nothing else changed' checks)."""
    return {
        str(p.relative_to(root)): p.stat().st_size for p in sorted(root.rglob("*")) if p.is_file()
    }
