"""Deterministic Agensi skill ZIP builder + validator (M4 step 1).

The package is built from an explicit allowlist under ``skill/`` plus the
repository root ``LICENSE``:

    SKILL.md  LICENSE  scripts/docint.py  references/<name>.md
    assets/report-template.md

``LICENSE`` is copied byte-for-byte from the repository root. A generated
``MANIFEST.sha256`` entry hashes every other entry. Anything else in the
tree — tests, eval corpora, caches, secrets, workspace data — fails the
build. Symlinks anywhere in the tree are rejected. ZIP entries use fixed
timestamps/attributes and sorted names, so identical inputs produce
byte-identical archives.

No assumption is made that the host runtime can execute scripts or
install dependencies; see docs/PACKAGING.md for the open questions.
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
import sys
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SKILL_DIR = REPO_ROOT / "skill"
DEFAULT_OUT = REPO_ROOT / "dist" / "document-intelligence-agent-skill.zip"
PACKAGE_NAME = "document-intelligence-agent"
MANIFEST_NAME = "MANIFEST.sha256"
LICENSE_NAME = "LICENSE"
_SKILL_TREE_FILES = (
    "SKILL.md",
    "scripts/docint.py",
    "references/cli.md",
    "references/evidence-rules.md",
    "references/workflows.md",
    "references/troubleshooting.md",
    "assets/report-template.md",
)
REQUIRED_FILES = (*_SKILL_TREE_FILES, LICENSE_NAME)
_ZIP_TIMESTAMP = (2024, 1, 1, 0, 0, 0)
_MAX_TOTAL_BYTES = 50 * 1024 * 1024
_MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
_MAX_ENTRY_BYTES = 20 * 1024 * 1024
_MAX_ENTRIES = 100
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
_HEX_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SECRET_PATTERNS = (
    ("private-key-marker", re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("aws-access-key-id", re.compile(rb"\bAKIA[0-9A-Z]{16}\b")),
    ("github-token", re.compile(rb"\bgh[pousr]_[A-Za-z0-9_]{20,200}\b")),
    ("slack-token", re.compile(rb"\bxox[baprs]-[A-Za-z0-9-]{10,200}\b")),
    ("openai-style-secret", re.compile(rb"\bsk-[A-Za-z0-9]{24,200}\b")),
)
_SECRET_SCAN_OVERLAP = 256
_EOCD_SIG = b"PK\x05\x06"
_ZIP64_LOCATOR_SIG = b"PK\x06\x07"
_ZIP64_EOCD_SIG = b"PK\x06\x06"
_EOCD_SIZE = 22
_MAX_ZIP_COMMENT = 0xFFFF
_ZIP64_LOCATOR_SIZE = 20
_ZIP64_EOCD_FIXED_SIZE = 56
_ZIP64_EOCD_FIELDS_SIZE = 44


def parse_skill_frontmatter(text: str) -> dict:
    """Parse the simple ``key: value`` YAML frontmatter of SKILL.md."""
    if not text.startswith("---\n"):
        raise ValueError("SKILL.md must start with a YAML frontmatter block (---).")
    closing = text.find("\n---\n", 4)
    if closing < 0:
        raise ValueError("SKILL.md frontmatter is not terminated.")
    fields: dict[str, str] = {}
    for line in text[4:closing].splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep or not key.strip():
            raise ValueError(f"invalid frontmatter line: {line!r}")
        fields[key.strip()] = value.strip().strip("\"'")
    return fields


def validate_skill_md(text: str, *, expected_name: str = PACKAGE_NAME) -> dict:
    fields = parse_skill_frontmatter(text)
    unknown = sorted(set(fields) - {"name", "description"})
    if unknown:
        raise ValueError(f"SKILL.md frontmatter has unsupported keys: {', '.join(unknown)}.")
    name = fields.get("name", "")
    description = fields.get("description", "")
    if _NAME_RE.fullmatch(name) is None:
        raise ValueError(f"SKILL.md name is invalid: {name!r}")
    if name != expected_name:
        raise ValueError(f"SKILL.md name must be {expected_name!r}, got {name!r}.")
    if len(description) < 20:
        raise ValueError("SKILL.md description is missing or too short.")
    return fields


def _secret_pattern_names(data: bytes) -> list[str]:
    """Return names of likely secret patterns found; never return matched values."""
    return [label for label, pattern in _SECRET_PATTERNS if pattern.search(data)]


def _validate_canonical_entry_name(name: object) -> str:
    """Validate an archive name is canonical and exactly package-safe."""
    if not isinstance(name, str) or not name:
        raise ValueError("unsafe entry path: empty name")
    if "\\" in name:
        raise ValueError(f"unsafe entry path: {name!r} (backslash)")
    if _CONTROL_RE.search(name):
        raise ValueError(f"unsafe entry path: {name!r} (control/NUL character)")
    if name.startswith("/") or name.endswith("/"):
        raise ValueError(f"unsafe entry path: {name!r}")
    if "//" in name:
        raise ValueError(f"unsafe entry path: {name!r} (empty segment)")
    parts = name.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"unsafe entry path: {name!r}")
    if PurePosixPath(name).as_posix() != name:
        raise ValueError(f"unsafe entry path: {name!r} (non-canonical)")
    return name


def _validate_regular_zip_mode(info: zipfile.ZipInfo) -> None:
    """Accept regular-file metadata; reject directories and special types."""
    unix_mode = (info.external_attr >> 16) & 0o170000
    # ZIP entries produced on Windows often have unix_mode == 0. Directory
    # entries are distinguished by name suffix and DOS directory attrs.
    dos_directory = bool(info.external_attr & 0x10)
    if info.is_dir() or dos_directory:
        raise ValueError("directory entries are not allowed")
    if unix_mode not in {0, 0o100000}:
        raise ValueError("special/symlink/directory ZIP entry is not allowed")
    if dos_directory:
        raise ValueError("directory entries are not allowed")


def _parse_manifest(payload: bytes, expected_names: set[str]) -> dict[str, str]:
    """Strictly parse exactly one valid SHA-256 line per expected file."""
    try:
        text = payload.decode("ascii")
    except UnicodeDecodeError:
        raise ValueError("manifest is not ASCII") from None
    if "\x00" in text:
        raise ValueError("manifest contains a NUL character")
    lines = text.splitlines()
    if not text.endswith("\n"):
        raise ValueError("manifest must end with a newline")
    if any(line == "" for line in lines):
        raise ValueError("manifest contains a blank line")
    if len(lines) != len(expected_names):
        raise ValueError(
            f"manifest line count mismatch: got {len(lines)}, expected {len(expected_names)}"
        )

    entries: dict[str, str] = {}
    for line in lines:
        if "  " not in line:
            raise ValueError(f"malformed manifest line: {line!r}")
        digest, sep, name = line.partition("  ")
        if sep != "  " or len(digest) != 64:
            raise ValueError(f"malformed manifest line: {line!r}")
        if not name or "  " in name or name.endswith("/") or "\\" in name:
            raise ValueError(f"malformed manifest entry name: {name!r}")
        if _HEX_SHA256_RE.fullmatch(digest) is None:
            raise ValueError(f"invalid SHA-256 in manifest line: {line!r}")
        if name not in expected_names:
            raise ValueError(f"unexpected manifest entry: {name!r}")
        if name in entries:
            raise ValueError(f"duplicate manifest entry: {name!r}")
        entries[name] = digest
    if set(entries) != expected_names:
        missing = sorted(expected_names - set(entries))
        raise ValueError(f"manifest missing entries: {', '.join(missing)}")
    # P1.2 requires the generator to emit sorted entries. The validator
    # verifies completeness and uniqueness independently; existing packages
    # with a historically valid deterministic order remain accepted.
    return entries


def _scan_skill_tree(skill_dir: Path) -> list[str]:
    """Return sorted allowlisted relative paths; reject anything else."""
    if not skill_dir.is_dir():
        raise ValueError(f"skill directory not found: {skill_dir}")
    found: list[str] = []
    for path in sorted(skill_dir.rglob("*")):
        rel = path.relative_to(skill_dir)
        if path.is_symlink():
            raise ValueError(f"symlink in skill tree is not allowed: {rel.as_posix()}")
        if path.is_dir():
            continue
        posix = rel.as_posix()
        if posix not in _SKILL_TREE_FILES:
            raise ValueError(f"unexpected file in skill tree (not on allowlist): {posix}")
        found.append(posix)
    missing = [name for name in _SKILL_TREE_FILES if name not in found]
    if missing:
        raise ValueError(f"missing required skill files: {', '.join(missing)}")
    return found


def build_package(skill_dir: Path = DEFAULT_SKILL_DIR, out_path: Path = DEFAULT_OUT) -> dict:
    files = _scan_skill_tree(skill_dir)
    payloads: dict[str, bytes] = {}
    for rel in files:
        payloads[rel] = (skill_dir / rel).read_bytes()
    license_path = REPO_ROOT / LICENSE_NAME
    if license_path.is_symlink() or not license_path.is_file():
        raise ValueError(f"root license file is missing or not a regular file: {license_path}")
    payloads[LICENSE_NAME] = license_path.read_bytes()
    for rel, payload in payloads.items():
        secret_patterns = _secret_pattern_names(payload)
        if secret_patterns:
            labels = ", ".join(secret_patterns)
            raise ValueError(
                f"possible secret pattern(s) {labels} detected in {rel}; matched values redacted"
            )
    validate_skill_md(payloads["SKILL.md"].decode("utf-8"))

    # Generate exactly one SHA-256 line for every required payload file,
    # sorted by canonical name. Unknown staged files are rejected before this.
    sorted_payload_names = sorted(set(REQUIRED_FILES))
    if set(payloads) != set(REQUIRED_FILES):
        missing = sorted(set(REQUIRED_FILES) - set(payloads))
        unexpected = sorted(set(payloads) - set(REQUIRED_FILES))
        raise ValueError(f"package payload mismatch; missing={missing}, unexpected={unexpected}")
    manifest_lines = [
        f"{hashlib.sha256(payloads[rel]).hexdigest()}  {rel}" for rel in sorted_payload_names
    ]
    payloads[MANIFEST_NAME] = ("\n".join(manifest_lines) + "\n").encode("utf-8")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".tmp.zip")
    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in sorted(payloads):
            info = zipfile.ZipInfo(rel, date_time=_ZIP_TIMESTAMP)
            info.create_system = 3
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, payloads[rel])
    tmp_path.replace(out_path)
    data = out_path.read_bytes()
    return {
        "path": str(out_path),
        "sha256": hashlib.sha256(data).hexdigest(),
        "size_bytes": len(data),
        "files": sorted(payloads),
    }


def _stream_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while True:
            block = source.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _zip64_eocd_valid(fp, eocd_pos: int) -> bool:
    """Validate the ZIP64 locator/record immediately preceding the EOCD."""
    if eocd_pos < _ZIP64_LOCATOR_SIZE:
        return False
    locator_pos = eocd_pos - _ZIP64_LOCATOR_SIZE
    fp.seek(locator_pos)
    locator = fp.read(_ZIP64_LOCATOR_SIZE)
    if len(locator) != _ZIP64_LOCATOR_SIZE or not locator.startswith(_ZIP64_LOCATOR_SIG):
        return False
    locator_disk, zip64_offset, total_disks = struct.unpack("<IQI", locator[4:])
    if locator_disk != 0 or total_disks != 1:
        return False
    if zip64_offset + _ZIP64_EOCD_FIXED_SIZE > locator_pos:
        return False
    fp.seek(zip64_offset)
    header = fp.read(12)
    if len(header) != 12 or not header.startswith(_ZIP64_EOCD_SIG):
        return False
    record_size = int.from_bytes(header[4:12], "little")
    if record_size < _ZIP64_EOCD_FIELDS_SIZE:
        return False
    # The ZIP64 record (including any extensible data sector) must end
    # exactly where the locator begins, with no gap or overlap.
    if zip64_offset + 12 + record_size != locator_pos:
        return False
    body = fp.read(_ZIP64_EOCD_FIELDS_SIZE)
    if len(body) != _ZIP64_EOCD_FIELDS_SIZE:
        return False
    (
        _version_made,
        _version_needed,
        disk_number,
        cd_disk,
        entries_disk,
        entries_total,
        cd_size,
        cd_offset,
    ) = struct.unpack("<HHIIQQQQ", body)
    if disk_number != 0 or cd_disk != 0:
        return False
    if entries_disk != entries_total:
        return False
    return cd_offset + cd_size == zip64_offset


def _eocd_candidate_valid(fp, record: bytes, eocd_pos: int, *, allow_concat: bool = False) -> bool:
    """Structurally validate one EOCD candidate that ends at physical EOF."""
    if len(record) != _EOCD_SIZE or not record.startswith(_EOCD_SIG):
        return False
    (
        disk_number,
        cd_disk,
        entries_disk,
        entries_total,
        cd_size,
        cd_offset,
        _comment_len,
    ) = struct.unpack("<HHHHIIH", record[4:])
    if disk_number != 0 or cd_disk != 0:
        return False

    has_zip64_locator = False
    if eocd_pos >= _ZIP64_LOCATOR_SIZE:
        fp.seek(eocd_pos - _ZIP64_LOCATOR_SIZE)
        locator_sig = fp.read(4)
        has_zip64_locator = locator_sig == _ZIP64_LOCATOR_SIG
    zip64_sentinel = (
        entries_disk == 0xFFFF
        or entries_total == 0xFFFF
        or cd_size == 0xFFFFFFFF
        or cd_offset == 0xFFFFFFFF
    )
    if has_zip64_locator:
        if not _zip64_eocd_valid(fp, eocd_pos):
            return False
        # Read the ZIP64 record again to ensure the legacy EOCD fields are
        # either sentinels or agree with the authoritative ZIP64 values.
        if eocd_pos < _ZIP64_LOCATOR_SIZE:
            return False
        locator_pos = eocd_pos - _ZIP64_LOCATOR_SIZE
        fp.seek(locator_pos)
        locator = fp.read(_ZIP64_LOCATOR_SIZE)
        zip64_offset = int.from_bytes(locator[8:16], "little")
        fp.seek(zip64_offset + 12)
        body = fp.read(_ZIP64_EOCD_FIELDS_SIZE)
        if len(body) != _ZIP64_EOCD_FIELDS_SIZE:
            return False
        (
            _vm,
            _vn,
            _disk,
            _cd_disk,
            z_entries_disk,
            z_entries_total,
            z_cd_size,
            z_cd_offset,
        ) = struct.unpack("<HHIIQQQQ", body)
        if entries_disk != 0xFFFF and entries_disk != z_entries_disk:
            return False
        if entries_total != 0xFFFF and entries_total != z_entries_total:
            return False
        if cd_size != 0xFFFFFFFF and cd_size != z_cd_size:
            return False
        return cd_offset == 0xFFFFFFFF or cd_offset == z_cd_offset
    if zip64_sentinel:
        return False
    if entries_disk != entries_total:
        return False
    # For a single-disk archive the central directory must end exactly at
    # the EOCD start; this also rejects prepended/concatenated data.
    if allow_concat:
        return cd_offset + cd_size <= eocd_pos
    return cd_offset + cd_size == eocd_pos


def _validate_eocd_at_eof(path: Path, physical_size: int) -> int:
    """Find and validate the EOCD that ends exactly at physical EOF.

    The EOCD may carry up to 65535 comment bytes, and that comment may
    itself contain bytes that look like an EOCD signature. We therefore
    test every signature candidate against the declared comment length and
    structural central-directory offsets instead of trusting the last raw
    signature match.
    """
    if physical_size < _EOCD_SIZE:
        raise ValueError("package zip has trailing data or is not a ZIP archive (missing EOCD)")
    tail_len = min(physical_size, _EOCD_SIZE + _MAX_ZIP_COMMENT)
    with path.open("rb") as fp:
        fp.seek(physical_size - tail_len)
        tail = fp.read(tail_len)
        if len(tail) != tail_len:
            raise ValueError("package zip changed size while reading archive trailer")
        candidates: list[int] = []
        prefixed_candidates: list[int] = []
        search_end = len(tail)
        while True:
            index = tail.rfind(_EOCD_SIG, 0, search_end)
            if index < 0:
                break
            search_end = index
            if len(tail) - index < _EOCD_SIZE:
                continue
            absolute = physical_size - tail_len + index
            comment_len = int.from_bytes(tail[index + 20 : index + 22], "little")
            if absolute + _EOCD_SIZE + comment_len != physical_size:
                continue
            record = tail[index : index + _EOCD_SIZE]
            if _eocd_candidate_valid(fp, record, absolute):
                candidates.append(absolute)
            elif _eocd_candidate_valid(fp, record, absolute, allow_concat=True):
                prefixed_candidates.append(absolute)
    if not candidates:
        if prefixed_candidates:
            raise ValueError("prefixed/self-extracting ZIP archives are not supported")
        raise ValueError("package zip has trailing data or does not end at a valid ZIP EOCD record")
    if len(candidates) != 1:
        raise ValueError("package zip has ambiguous EOCD records at end of archive")
    return candidates[0]


class _EocdAtEofReader:
    """File-like view of a physically-validated archive for ``zipfile``.

    Python's ``zipfile`` scans the tail for a raw EOCD signature and can
    misparse valid comments that happen to contain that byte sequence. The
    physical archive has already been proved to end exactly at its EOCD, so
    this view hides only the validated comment bytes from the metadata
    reader (the trailing 22-byte EOCD record has its comment length zeroed).
    """

    def __init__(self, stream, eocd_pos: int) -> None:
        self._stream = stream
        self._end = eocd_pos + _EOCD_SIZE
        self._comment_len_offset = eocd_pos + 20
        self._pos = 0
        self.name = getattr(stream, "name", None)

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if whence == os.SEEK_SET:
            target = offset
        elif whence == os.SEEK_CUR:
            target = self._pos + offset
        elif whence == os.SEEK_END:
            target = self._end + offset
        else:
            raise ValueError(f"invalid whence ({whence}, should be 0, 1 or 2)")
        if target < 0:
            raise ValueError("negative seek position")
        self._pos = target
        return self._pos

    def read(self, size: int = -1) -> bytes:
        remaining = max(0, self._end - self._pos)
        if size is None or size < 0:
            count = remaining
        else:
            count = min(size, remaining)
        if count == 0:
            return b""
        read_start = self._pos
        self._stream.seek(read_start)
        data = self._stream.read(count)
        self._pos = read_start + len(data)
        patch_start = self._comment_len_offset
        patch_end = patch_start + 2
        overlap_start = max(read_start, patch_start)
        overlap_end = min(read_start + len(data), patch_end)
        if overlap_start < overlap_end:
            patched = bytearray(data)
            rel_start = overlap_start - read_start
            rel_end = overlap_end - read_start
            patched[rel_start:rel_end] = b"\x00" * (rel_end - rel_start)
            data = bytes(patched)
        return data


@contextmanager
def _validated_zip_reader(path: Path, eocd_pos: int):
    """Yield a ZipFile, normalizing malformed metadata to ``ValueError``."""
    with path.open("rb") as raw:
        try:
            with zipfile.ZipFile(_EocdAtEofReader(raw, eocd_pos)) as zf:
                yield zf
        except zipfile.BadZipFile as exc:
            raise ValueError(f"malformed ZIP central directory or metadata: {exc}") from None


def validate_package_zip(path: Path) -> dict:
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"package zip not found: {path}")
    # Reject based on filesystem metadata before opening/parsing the archive.
    physical_size = path.stat().st_size
    if physical_size > _MAX_ARCHIVE_BYTES:
        raise ValueError(f"physical ZIP size exceeds {_MAX_ARCHIVE_BYTES} bytes ({physical_size})")
    eocd_pos = _validate_eocd_at_eof(path, physical_size)

    # Metadata pass: validate names, types and declared limits before any
    # payload decompression or in-memory allocation. Prefixed/self-extracting
    # archives are intentionally unsupported: the first member must begin at
    # byte zero, making package bytes and archive payload unambiguous.
    # The reader view exposes only bytes through the validated EOCD so
    # zipfile cannot be confused by comment contents or trailing bytes.
    with _validated_zip_reader(path, eocd_pos) as zf:
        infos = zf.infolist()
        if infos and infos[0].header_offset != 0:
            raise ValueError("prefixed/self-extracting ZIP archives are not supported")
        if len(infos) > _MAX_ENTRIES:
            raise ValueError(f"too many entries in package zip ({len(infos)})")

        names: list[str] = []
        total_declared = 0
        for info in infos:
            name = _validate_canonical_entry_name(info.filename)
            if name in names:
                raise ValueError("duplicate entries in package zip")
            names.append(name)
            _validate_regular_zip_mode(info)

            if info.file_size < 0:
                raise ValueError(f"invalid negative size for {name!r}")
            if info.file_size > _MAX_ENTRY_BYTES:
                raise ValueError(
                    f"entry exceeds per-entry limit: {name!r} ({info.file_size} bytes)"
                )
            total_declared += info.file_size
            if total_declared > _MAX_TOTAL_BYTES:
                raise ValueError("package exceeds the 50 MB aggregate limit")

        expected = set(REQUIRED_FILES) | {MANIFEST_NAME}
        if set(names) != expected:
            raise ValueError(
                f"package entries mismatch; missing={sorted(expected - set(names))} "
                f"unexpected={sorted(set(names) - expected)}"
            )

        # Stream payloads and hash, without assembling payload bytes in memory
        # except for the tiny text/manifest/SKILL payloads, or the data that
        # will be needed for frontmatter/manifest parsing.
        payloads: dict[str, bytes] = {}
        manifests: dict[str, str] = {}
        total_actual = 0
        for info in infos:
            name = info.filename
            digest = hashlib.sha256()
            actual = 0
            secret_tail = b""
            secret_labels: set[str] = set()
            try:
                with zf.open(info, "r") as source:
                    while True:
                        chunk = source.read(64 * 1024)
                        if not chunk:
                            break
                        actual += len(chunk)
                        total_actual += len(chunk)
                        digest.update(chunk)
                        scan_data = secret_tail + chunk
                        secret_labels.update(_secret_pattern_names(scan_data))
                        secret_tail = scan_data[-_SECRET_SCAN_OVERLAP:]
                        if actual > _MAX_ENTRY_BYTES:
                            raise ValueError(
                                f"entry exceeds per-entry limit while reading: {name!r}"
                            )
                        if total_actual > _MAX_TOTAL_BYTES:
                            raise ValueError("package exceeds aggregate limit while reading")
            except zipfile.BadZipFile as exc:
                raise ValueError(f"CRC or ZIP corruption in {name!r}: {exc}") from None
            except RuntimeError as exc:
                raise ValueError(f"CRC or ZIP corruption in {name!r}: {exc}") from None

            if actual != info.file_size:
                raise ValueError(
                    f"decompressed size mismatch for {name!r}: "
                    f"declared {info.file_size}, actual {actual}"
                )
            if secret_labels:
                labels = ", ".join(sorted(secret_labels))
                raise ValueError(
                    f"possible secret pattern(s) {labels} detected in {name!r}; matched values redacted"
                )
            manifests[name] = digest.hexdigest()

            # Only text-controlled allowlisted entries need in-memory payloads.
            # Re-open would be redundant after hashing, so no payload cache is
            # retained here. Frontmatter/manifest are parsed below by re-reading
            # their bounded entries.
            if name in {"SKILL.md", MANIFEST_NAME}:
                with zf.open(info, "r") as source:
                    payloads[name] = source.read(_MAX_ENTRY_BYTES + 1)
                    if len(payloads[name]) != actual:
                        raise ValueError(f"decompressed size changed while reading {name!r}")

    validate_skill_md(payloads["SKILL.md"].decode("utf-8"))
    manifest_entries = _parse_manifest(payloads[MANIFEST_NAME], set(REQUIRED_FILES))
    if set(manifest_entries) != set(REQUIRED_FILES):
        raise ValueError("manifest coverage does not match expected payload set")

    for name in sorted(REQUIRED_FILES):
        if not isinstance(manifest_entries[name], str):
            raise TypeError(f"invalid manifest hash type for {name!r}")
        if manifest_entries[name] != manifests[name]:
            raise ValueError(f"manifest hash mismatch for {name!r}")

    archive_sha256 = _stream_sha256(path)
    final_size = path.stat().st_size
    if final_size != physical_size:
        raise ValueError("package archive changed size during validation")
    return {
        "path": str(path),
        "sha256": archive_sha256,
        "size_bytes": final_size,
        "files": sorted(names),
        "total_uncompressed_bytes": total_actual,
    }


def main(argv: list[str] | None = None) -> int:
    import json

    argv = list(sys.argv[1:] if argv is None else argv)
    skill_dir = (
        Path(argv[argv.index("--skill-dir") + 1]) if "--skill-dir" in argv else DEFAULT_SKILL_DIR
    )
    out = Path(argv[argv.index("--out") + 1]) if "--out" in argv else DEFAULT_OUT
    try:
        summary = build_package(skill_dir, out)
        validated = validate_package_zip(out)
    except (OSError, ValueError) as exc:
        print(f"package build/validation failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"ok": True, "built": summary, "validated": validated}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
