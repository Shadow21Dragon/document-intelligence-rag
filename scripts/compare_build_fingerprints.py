#!/usr/bin/env python3
"""Fail if the Ubuntu/Windows × Python 3.11/3.12 artifact hashes differ."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

EXPECTED_BUILDS = {
    "ubuntu-latest-py3.11",
    "ubuntu-latest-py3.12",
    "windows-latest-py3.11",
    "windows-latest-py3.12",
}
_HASH_KEYS = ("bundle_sha256", "zip_sha256")
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")


def _load_fingerprint(path: Path) -> dict:
    def reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
        result: dict = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate key {key!r} in {path}")
            result[key] = value
        return result

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=reject_duplicate_keys)
    if not isinstance(data, dict):
        raise ValueError(f"fingerprint in {path} must be a JSON object")  # noqa: TRY004
    return data


def compare_fingerprints(root: Path) -> dict:
    found: dict[str, dict] = {}
    seen_paths: dict[str, Path] = {}
    for path in sorted(root.glob("**/artifact-hashes.json")):
        build = path.parent.name
        if build in found:
            raise ValueError(
                f"duplicate fingerprint for build {build}: {seen_paths[build]} and {path}"
            )
        data = _load_fingerprint(path)
        normalized = dict(data)
        for key in _HASH_KEYS:
            value = data.get(key)
            if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
                raise ValueError(
                    f"invalid {key} in {path}: expected exactly 64 hexadecimal characters"
                )
            normalized[key] = value.lower()
        found[build] = normalized
        seen_paths[build] = path

    missing = EXPECTED_BUILDS - set(found)
    extra = set(found) - EXPECTED_BUILDS
    if missing or extra:
        raise ValueError(
            f"matrix fingerprint set mismatch; missing={sorted(missing)}, extra={sorted(extra)}"
        )

    mismatches = {}
    for key in _HASH_KEYS:
        values = {build: found[build][key] for build in sorted(found)}
        if len(set(values.values())) != 1:
            mismatches[key] = values
    return {"ok": not mismatches, "builds": sorted(found), "mismatches": mismatches}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path, help="directory containing downloaded build artifacts")
    args = parser.parse_args()
    try:
        result = compare_fingerprints(args.root)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
