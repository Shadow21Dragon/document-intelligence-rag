"""Cross-platform fingerprint writer/comparator tests."""

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def load_script(name):
    path = REPO / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


writer = load_script("build_fingerprint")
comparator = load_script("compare_build_fingerprints")


def _write_fingerprints(root, mutate=None):
    for build in sorted(comparator.EXPECTED_BUILDS):
        bundle_hash = "a" * 64
        zip_hash = "b" * 64
        if mutate and build == mutate[0]:
            bundle_hash = mutate[1]
        (root / build).mkdir(parents=True)
        (root / build / "artifact-hashes.json").write_text(
            json.dumps({"bundle_sha256": bundle_hash, "zip_sha256": zip_hash}),
            encoding="utf-8",
        )


def test_fingerprint_writer_hashes_files(tmp_path):
    bundle = tmp_path / "bundle.py"
    package = tmp_path / "skill.zip"
    bundle.write_bytes(b"bundle bytes")
    package.write_bytes(b"zip bytes")
    result = writer.fingerprint(bundle, package)
    import hashlib

    assert result["bundle_sha256"] == hashlib.sha256(b"bundle bytes").hexdigest()
    assert result["zip_sha256"] == hashlib.sha256(b"zip bytes").hexdigest()
    assert result["bundle_size"] == len(b"bundle bytes")
    assert result["zip_size"] == len(b"zip bytes")


def test_cross_platform_hashes_match(tmp_path):
    _write_fingerprints(tmp_path)
    result = comparator.compare_fingerprints(tmp_path)
    assert result["ok"] is True
    assert set(result["builds"]) == comparator.EXPECTED_BUILDS
    assert result["mismatches"] == {}


def test_cross_platform_hash_mismatch_fails(tmp_path):
    _write_fingerprints(tmp_path, mutate=("windows-latest-py3.12", "c" * 64))
    result = comparator.compare_fingerprints(tmp_path)
    assert result["ok"] is False
    assert "bundle_sha256" in result["mismatches"]


def test_missing_matrix_build_fails(tmp_path):
    _write_fingerprints(tmp_path)
    (tmp_path / "windows-latest-py3.12" / "artifact-hashes.json").unlink()
    with pytest.raises(ValueError, match="fingerprint set mismatch"):
        comparator.compare_fingerprints(tmp_path)


def test_malformed_fingerprint_fails(tmp_path):
    _write_fingerprints(tmp_path)
    target = tmp_path / "ubuntu-latest-py3.11" / "artifact-hashes.json"
    target.write_text(json.dumps({"bundle_sha256": "bad", "zip_sha256": "b" * 64}))
    with pytest.raises(ValueError, match="invalid bundle_sha256"):
        comparator.compare_fingerprints(tmp_path)


@pytest.mark.parametrize(
    "value",
    [
        "g" * 64,
        "z" * 64,
        "A" * 63 + "!",
        "-" * 64,
        " " * 64,
        "a" * 63 + "g",
    ],
)
def test_64_char_non_hex_fingerprint_fails(tmp_path, value):
    _write_fingerprints(tmp_path, mutate=("ubuntu-latest-py3.11", value))
    with pytest.raises(ValueError, match="invalid bundle_sha256"):
        comparator.compare_fingerprints(tmp_path)


def test_fingerprint_hex_case_is_normalized(tmp_path):
    _write_fingerprints(tmp_path)
    target = tmp_path / "ubuntu-latest-py3.11" / "artifact-hashes.json"
    target.write_text(json.dumps({"bundle_sha256": "A" * 64, "zip_sha256": "B" * 64}))
    result = comparator.compare_fingerprints(tmp_path)
    assert result["ok"] is True
    assert result["mismatches"] == {}


def test_fingerprint_missing_hash_key_fails(tmp_path):
    _write_fingerprints(tmp_path)
    target = tmp_path / "ubuntu-latest-py3.11" / "artifact-hashes.json"
    target.write_text(json.dumps({"bundle_sha256": "a" * 64}))
    with pytest.raises(ValueError, match="invalid zip_sha256"):
        comparator.compare_fingerprints(tmp_path)


def test_fingerprint_duplicate_json_key_fails(tmp_path):
    _write_fingerprints(tmp_path)
    target = tmp_path / "ubuntu-latest-py3.11" / "artifact-hashes.json"
    target.write_text(
        '{"bundle_sha256": "'
        + "a" * 64
        + '", "bundle_sha256": "'
        + "a" * 64
        + '", "zip_sha256": "'
        + "b" * 64
        + '"}'
    )
    with pytest.raises(ValueError, match="duplicate key"):
        comparator.compare_fingerprints(tmp_path)


def test_fingerprint_non_object_json_fails(tmp_path):
    _write_fingerprints(tmp_path)
    target = tmp_path / "ubuntu-latest-py3.11" / "artifact-hashes.json"
    target.write_text("[]")
    with pytest.raises(ValueError, match="must be a JSON object"):
        comparator.compare_fingerprints(tmp_path)


def test_unexpected_environment_fails(tmp_path):
    _write_fingerprints(tmp_path)
    extra = tmp_path / "macos-latest-py3.11"
    extra.mkdir()
    (extra / "artifact-hashes.json").write_text(
        json.dumps({"bundle_sha256": "a" * 64, "zip_sha256": "b" * 64})
    )
    with pytest.raises(ValueError, match="fingerprint set mismatch"):
        comparator.compare_fingerprints(tmp_path)


def test_duplicate_environment_fails(tmp_path):
    _write_fingerprints(tmp_path)
    duplicate = tmp_path / "duplicate" / "windows-latest-py3.11"
    duplicate.mkdir(parents=True)
    (duplicate / "artifact-hashes.json").write_text(
        json.dumps({"bundle_sha256": "a" * 64, "zip_sha256": "b" * 64})
    )
    with pytest.raises(ValueError, match="duplicate fingerprint for build"):
        comparator.compare_fingerprints(tmp_path)
