#!/usr/bin/env python3
"""Write deterministic SHA-256 fingerprints for generated packaging artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def fingerprint(bundle: Path, package: Path) -> dict:
    if not bundle.is_file() or not package.is_file():
        raise ValueError("bundle and package must both exist")
    return {
        "bundle_sha256": sha256_file(bundle),
        "bundle_size": bundle.stat().st_size,
        "zip_sha256": sha256_file(package),
        "zip_size": package.stat().st_size,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, default=Path("skill/scripts/docint.py"))
    parser.add_argument(
        "--package", type=Path, default=Path("dist/document-intelligence-agent-skill.zip")
    )
    parser.add_argument("--out", type=Path, default=Path("dist/artifact-hashes.json"))
    args = parser.parse_args()
    try:
        result = fingerprint(args.bundle, args.package)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
