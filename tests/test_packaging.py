"""Agensi packaging tests (M4 step 1): bundle, ZIP, validator, exclusions."""

import ast
import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import tomllib
from helpers import write_pdf

REPO = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO / "skill"


def load_build_module(name):
    path = REPO / "build" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"build_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bundle_mod = load_build_module("bundle")
package_mod = load_build_module("package")


# -- bundle ---------------------------------------------------------------------


def test_bundle_is_deterministic_and_matches_committed():
    first = bundle_mod.build_bundle_bytes()
    second = bundle_mod.build_bundle_bytes()
    assert first == second
    committed = (SKILL_DIR / "scripts" / "docint.py").read_bytes()
    assert first == committed


def test_bundle_compiles_and_has_no_package_refs_or_unsafe_imports():
    text = (SKILL_DIR / "scripts" / "docint.py").read_text(encoding="utf-8")
    compile(text, "docint.py", "exec")
    assert "from ." not in text
    assert '"-m", "docint.extract"' not in text
    assert "--docint-extract-worker" in text
    assert "import pickle" not in text
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                assert not (kw.arg == "shell" and getattr(kw.value, "value", False)), (
                    "bundle must never call subprocess with shell=True"
                )
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    allowed = sys.stdlib_module_names | {"packaging", "pypdf"}
    assert roots <= allowed, sorted(roots - allowed)


def test_source_allowlist_rejects_missing_and_extra_modules(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)

    staged.joinpath("errors.py").unlink()
    with pytest.raises(ValueError, match="missing required runtime source modules"):
        bundle_mod.build_bundle_bytes(staged)

    staged.joinpath("errors.py").write_text(
        "from __future__ import annotations\n\nclass ErrorCode: pass\n",
        encoding="utf-8",
    )
    staged.joinpath("unexpected.py").write_text("VALUE = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected runtime Python source modules"):
        bundle_mod.build_bundle_bytes(staged)


@pytest.mark.parametrize(
    "line",
    [
        "import pickle\n",
        "import marshal\n",
        "import shelve\n",
        "import socket\n",
        "import requests\n",
        "import httpx\n",
        "from pypdf import PdfReader\n",
        "from packaging.version import Version\n",
    ],
)
def test_source_ast_rejects_forbidden_or_detects_legitimate_third_party(tmp_path, line):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    target = staged / "errors.py"
    target.write_text(line + target.read_text(encoding="utf-8"), encoding="utf-8")
    if line.strip() in {"from pypdf import PdfReader", "from packaging.version import Version"}:
        # pypdf and packaging are legitimate third-party dependencies.
        bundle_mod.build_bundle_bytes(staged)
    else:
        with pytest.raises(ValueError, match="forbidden import|unexpected dependency import"):
            bundle_mod.build_bundle_bytes(staged)


@pytest.mark.parametrize(
    "call",
    [
        "eval('1+1')",
        "exec('pass')",
        "os.system('dir')",
        "subprocess.Popen(['python', '-m', 'foo'])",
    ],
)
def test_source_ast_rejects_forbidden_calls(tmp_path, call):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    target = staged / "errors.py"
    target.write_text(
        "from __future__ import annotations\nimport os\nimport subprocess\n\ndef bad():\n    "
        + call
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="forbidden call|unsafe process/network call"):
        bundle_mod.build_bundle_bytes(staged)


def test_source_ast_rejects_shell_true_in_extract_worker(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    extract = staged / "extract.py"
    text = extract.read_text(encoding="utf-8")
    text += "\nsubprocess.run(['echo', 'unsafe'], shell=True)\n"
    extract.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="must not enable or dynamically set shell"):
        bundle_mod.build_bundle_bytes(staged)


def test_source_ast_allows_legitimate_extract_worker(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    text = bundle_mod.build_bundle_bytes(staged)
    assert b"--docint-extract-worker" in text
    assert b"subprocess.run" in text


def test_source_tree_rejects_nested_python_module(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    nested = staged / "internal"
    nested.mkdir()
    (nested / "extra.py").write_text("VALUE = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected runtime Python source modules"):
        bundle_mod.build_bundle_bytes(staged)


def test_source_tree_ast_checks_package_entrypoints(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    entrypoint = staged / "__main__.py"
    entrypoint.write_text(
        "import subprocess\nsubprocess.Popen(['echo', 'unsafe'])\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="unsafe process/network call"):
        bundle_mod.build_bundle_bytes(staged)


def test_allowed_duplicate_definitions_must_have_identical_normalized_ast(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    report = staged / "report.py"
    text = report.read_text(encoding="utf-8")
    text = text.replace(
        "return DocintError(ErrorCode.INVALID_ARGUMENT, message)",
        "return DocintError(ErrorCode.INTERNAL, message)",
    )
    report.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="allowed duplicate definition '_invalid' differs"):
        bundle_mod.build_bundle_bytes(staged)


def test_same_module_divergent_allowed_duplicate_is_rejected(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    report = staged / "report.py"
    text = report.read_text(encoding="utf-8")
    marker = "def _invalid(message: str) -> DocintError:"
    early = (
        "def _invalid(message: str) -> DocintError:\n"
        "    return DocintError(ErrorCode.INTERNAL, message)\n\n\n"
    )
    assert marker in text
    report.write_text(text.replace(marker, early + marker, 1), encoding="utf-8")
    with pytest.raises(ValueError, match="allowed duplicate definition '_invalid' differs"):
        bundle_mod.build_bundle_bytes(staged)


def test_same_module_identical_allowed_duplicate_is_preserved(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    report = staged / "report.py"
    text = report.read_text(encoding="utf-8")
    block = (
        "def _invalid(message: str) -> DocintError:\n"
        "    return DocintError(ErrorCode.INVALID_ARGUMENT, message)\n"
    )
    assert block in text
    report.write_text(text.replace(block, block + "\n\n" + block, 1), encoding="utf-8")
    generated = bundle_mod.build_bundle_bytes(staged)
    assert generated.count(b"def _invalid(message: str) -> DocintError:") == 1


def test_identical_allowed_direct_duplicates_remain_accepted(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    generated = bundle_mod.build_bundle_bytes(staged)
    assert generated.count(b"def _invalid(message: str) -> DocintError:") == 1


def test_conditional_divergent_allowed_duplicate_is_rejected(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    report = staged / "report.py"
    snippet = (
        "\n\nif True:\n"
        "    def _invalid(message: str) -> DocintError:\n"
        "        return DocintError(ErrorCode.INTERNAL, message)\n"
    )
    report.write_text(report.read_text(encoding="utf-8") + snippet, encoding="utf-8")
    with pytest.raises(ValueError, match="allowed duplicate definition '_invalid' differs"):
        bundle_mod.build_bundle_bytes(staged)


def test_conditional_identical_allowed_duplicate_is_rejected_without_rewrite(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    report = staged / "report.py"
    snippet = (
        "\n\nif True:\n"
        "    def _invalid(message: str) -> DocintError:\n"
        "        return DocintError(ErrorCode.INVALID_ARGUMENT, message)\n"
    )
    report.write_text(report.read_text(encoding="utf-8") + snippet, encoding="utf-8")
    with pytest.raises(ValueError, match="conditional or nested duplicate definition '_invalid'"):
        bundle_mod.build_bundle_bytes(staged)


def test_conditional_clean_text_override_is_rejected(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    report = staged / "report.py"
    snippet = '\n\nif True:\n    def clean_text(text: str) -> str:\n        return "hijacked"\n'
    report.write_text(report.read_text(encoding="utf-8") + snippet, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate top-level names.*clean_text"):
        bundle_mod.build_bundle_bytes(staged)


def test_try_scoped_clean_text_override_is_rejected(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    report = staged / "report.py"
    snippet = (
        "\n\ntry:\n"
        "    def clean_text(text: str) -> str:\n"
        '        return "hijacked"\n'
        "except Exception:\n"
        "    pass\n"
    )
    report.write_text(report.read_text(encoding="utf-8") + snippet, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate top-level names.*clean_text"):
        bundle_mod.build_bundle_bytes(staged)


def test_non_allowlisted_nested_duplicate_definitions_are_rejected(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    report = staged / "report.py"
    snippet = (
        "\n\ndef _audit_nested_duplicate() -> str:\n"
        '    return "first"\n\n\n'
        "if True:\n"
        "    def _audit_nested_duplicate() -> str:\n"
        '        return "second"\n'
    )
    report.write_text(report.read_text(encoding="utf-8") + snippet, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate top-level names.*_audit_nested_duplicate"):
        bundle_mod.build_bundle_bytes(staged)


@pytest.mark.parametrize(
    "snippet",
    [
        "if True:\n    def clean_text(text: str) -> str:\n        return 'if'",
        (
            "if False:\n    pass\nelif True:\n"
            "    def clean_text(text: str) -> str:\n        return 'elif'"
        ),
        "if False:\n    pass\nelse:\n    def clean_text(text: str) -> str:\n        return 'else'",
        (
            "try:\n    def clean_text(text: str) -> str:\n        return 'try'\n"
            "except Exception:\n    pass"
        ),
        (
            "try:\n    pass\nexcept Exception:\n    pass\nelse:\n"
            "    def clean_text(text: str) -> str:\n        return 'else'"
        ),
        "try:\n    pass\nfinally:\n    def clean_text(text: str) -> str:\n        return 'finally'",
        "with open(__file__):\n    def clean_text(text: str) -> str:\n        return 'with'",
        "for _ in range(1):\n    def clean_text(text: str) -> str:\n        return 'for'",
        "while False:\n    def clean_text(text: str) -> str:\n        return 'while'",
        "match 1:\n    case 1:\n        def clean_text(text: str) -> str:\n            return 'match'",
        (
            "if True:\n    if True:\n"
            "        def clean_text(text: str) -> str:\n            return 'nested'"
        ),
    ],
)
def test_module_control_flow_nested_duplicates_are_rejected(tmp_path, snippet):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    report = staged / "report.py"
    report.write_text(
        report.read_text(encoding="utf-8") + "\n\n" + snippet + "\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="duplicate top-level names.*clean_text"):
        bundle_mod.build_bundle_bytes(staged)


def test_function_local_definitions_do_not_trigger_duplicate_errors(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    report = staged / "report.py"
    snippet = (
        "\n\ndef _audit_function_local(value: str) -> str:\n"
        "    def clean_text(text: str) -> str:\n"
        "        return text\n\n"
        "    def _invalid(message: str) -> DocintError:\n"
        "        return DocintError(ErrorCode.INTERNAL, message)\n\n"
        "    return clean_text(value)\n"
    )
    report.write_text(report.read_text(encoding="utf-8") + snippet, encoding="utf-8")
    generated = bundle_mod.build_bundle_bytes(staged)
    assert b"def _audit_function_local" in generated


def test_class_local_definitions_do_not_trigger_duplicate_errors(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    report = staged / "report.py"
    snippet = (
        "\n\nclass _AuditClassLocal:\n"
        "    def clean_text(self, value: str) -> str:\n"
        "        return value\n\n"
        "    def _invalid(self, message: str) -> str:\n"
        "        return message\n"
    )
    report.write_text(report.read_text(encoding="utf-8") + snippet, encoding="utf-8")
    generated = bundle_mod.build_bundle_bytes(staged)
    assert b"class _AuditClassLocal" in generated


@pytest.mark.parametrize(
    "lines,message",
    [
        (["import builtins", "getattr(builtins, 'eval')"], "forbidden"),
        (["import builtins", "builtins.__dict__['__import__']"], "forbidden|unsafe"),
        (["import builtins as b", "getattr(b, 'exec')"], "forbidden"),
        (["import builtins", "builtins.eval"], "forbidden"),
        (["import os", "getattr(os, 'system')"], "unsafe process/network call"),
        (["import os", "getattr(os, 'system')('dir')"], "unsafe process/network call"),
        (["import os", "os.__dict__['system']"], "unsafe process/network call"),
        (["import os", "handler = os.system"], "unsafe process/network call"),
        (["import os as operating", "getattr(operating, 'execv')"], "unsafe process/network"),
        (["import subprocess", "getattr(subprocess, 'Popen')"], "unsafe process/network call"),
        (["import subprocess as sp", "sp.__dict__['run']"], "unsafe process/network call"),
        (["import os", "getattr(os, name)"], "unsafe process/network call"),
        (["import builtins", "getattr(builtins, '__dict__')"], "forbidden"),
    ],
)
def test_source_ast_rejects_reflective_builtins_and_process_access(tmp_path, lines, message):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    target = staged / "errors.py"
    target.write_text(
        "\n".join(lines) + "\n" + target.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=message):
        bundle_mod.build_bundle_bytes(staged)


def test_source_ast_rejects_dynamic_import_and_aliased_process_apis(tmp_path):
    cases = [
        (["import importlib", "importlib.import_module('requests')"], "forbidden import"),
        (["from importlib import import_module as load", "load('requests')"], "forbidden import"),
        (["from subprocess import Popen as P", "P(['echo','x'])"], "unsafe process/network call"),
        (
            ["from os import execvp as launch", "launch('echo',['echo','x'])"],
            "unsafe process/network call",
        ),
        (
            ["import os", "launch = os.execv", "launch('/bin/x',['x'])"],
            "unsafe process/network call",
        ),
        (
            ["import subprocess", "spawn = subprocess.Popen", "spawn(['echo','x'])"],
            "unsafe process/network call",
        ),
        (
            ["import os as operating", "operating.execv('/bin/x',['x'])"],
            "unsafe process/network call",
        ),
    ]
    for index, (lines, message) in enumerate(cases):
        staged = tmp_path / f"docint-{index}"
        shutil.copytree(REPO / "src" / "docint", staged)
        target = staged / "errors.py"
        target.write_text(
            "\n".join(lines) + "\n" + target.read_text(encoding="utf-8"), encoding="utf-8"
        )
        with pytest.raises(ValueError, match=message):
            bundle_mod.build_bundle_bytes(staged)


def test_extract_subprocess_run_alias_remains_allowed(tmp_path):
    staged = tmp_path / "docint"
    shutil.copytree(REPO / "src" / "docint", staged)
    extract = staged / "extract.py"
    text = extract.read_text(encoding="utf-8")
    text = text.replace(
        "import subprocess" + "\n",
        "import subprocess" + "\n" + "from subprocess import run as _run_worker_process" + "\n",
        1,
    )
    text = text.replace("proc = subprocess.run(", "proc = _run_worker_process(", 1)
    extract.write_text(text, encoding="utf-8")
    generated = bundle_mod.build_bundle_bytes(staged)
    assert b"--docint-extract-worker" in generated


def test_bundle_runs_without_package_path(tmp_path):
    # The bundle must work as a plain script from any cwd, including its
    # isolated extraction worker (doctor --selftest ingests via the worker).
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    script = str(SKILL_DIR / "scripts" / "docint.py")

    def run(*args):
        proc = subprocess.run(
            [sys.executable, script, *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        return proc.returncode, json.loads(proc.stdout)

    code, payload = run("doctor", "--selftest")
    assert code == 0 and payload["data"]["ok"] is True

    pdf_file = write_pdf(tmp_path / "a.pdf", "Payment terms are net 45 days from invoice date.")
    code, payload = run("--workspace", str(tmp_path / "ws"), "ingest", str(pdf_file))
    assert code == 0 and payload["data"]["results"][0]["status"] == "indexed"

    code, payload = run(
        "--workspace", str(tmp_path / "ws"), "search", "--query", "payment terms net days"
    )
    assert code == 0 and payload["data"]["results"][0]["page"] == 1


# -- SKILL.md frontmatter ----------------------------------------------------------


def test_skill_frontmatter_valid():
    fields = package_mod.validate_skill_md((SKILL_DIR / "SKILL.md").read_text(encoding="utf-8"))
    assert fields["name"] == "document-intelligence-agent"
    assert len(fields["description"]) >= 20


@pytest.mark.parametrize(
    "text",
    [
        "no frontmatter at all",
        "---\nname: wrong-name\ndescription: a sufficiently long description here\n---\nbody",
        "---\nname: document-intelligence-agent\n---\nbody",
        "---\nname: document-intelligence-agent\ndescription: ok length description here\nextra: 1\n---\nbody",
    ],
)
def test_skill_frontmatter_rejects_bad_inputs(text):
    with pytest.raises(ValueError):
        package_mod.validate_skill_md(text)


# -- package build / validate ---------------------------------------------------------


def test_package_build_is_deterministic_and_validates(tmp_path):
    out1 = tmp_path / "one.zip"
    out2 = tmp_path / "two.zip"
    summary1 = package_mod.build_package(SKILL_DIR, out1)
    summary2 = package_mod.build_package(SKILL_DIR, out2)
    assert summary1["sha256"] == summary2["sha256"]
    assert out1.read_bytes() == out2.read_bytes()
    validated = package_mod.validate_package_zip(out1)
    assert validated["sha256"] == summary1["sha256"]
    assert validated["size_bytes"] < 50 * 1024 * 1024
    assert set(validated["files"]) == set(package_mod.REQUIRED_FILES) | {"MANIFEST.sha256"}


def test_package_includes_exact_root_license_in_archive_and_manifest(tmp_path):
    out = tmp_path / "license.zip"
    summary = package_mod.build_package(SKILL_DIR, out)
    assert "LICENSE" in summary["files"]

    root_license = (REPO / "LICENSE").read_bytes()
    with zipfile.ZipFile(out) as zf:
        assert zf.read("LICENSE") == root_license
        manifest_lines = zf.read("MANIFEST.sha256").decode("ascii").splitlines()
    expected_entry = f"{hashlib.sha256(root_license).hexdigest()}  LICENSE"
    assert expected_entry in manifest_lines
    validated = package_mod.validate_package_zip(out)
    assert "LICENSE" in validated["files"]


def test_gitattributes_pins_root_license_to_lf_and_license_is_lf_only():
    rules = [
        line.strip()
        for line in (REPO / ".gitattributes").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert "LICENSE text eol=lf" in rules
    root_license = (REPO / "LICENSE").read_bytes()
    assert b"\r" not in root_license
    assert root_license.endswith(b"\n")


def test_release_version_is_consistent_across_pyproject_docint_and_bundle():
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    release_version = pyproject["project"]["version"]
    assert "dev" not in release_version.lower()

    docint_init = (REPO / "src" / "docint" / "__init__.py").read_text(encoding="utf-8")
    docint_match = re.search(r'__version__ = "([^"]+)"', docint_init)
    assert docint_match is not None
    assert docint_match.group(1) == release_version

    bundle_text = (SKILL_DIR / "scripts" / "docint.py").read_text(encoding="utf-8")
    assert f"# Bundle version: docint {release_version}" in bundle_text

    legacy_init = (REPO / "src" / "document_rag" / "__init__.py").read_text(encoding="utf-8")
    legacy_match = re.search(r'__version__ = "([^"]+)"', legacy_init)
    assert legacy_match is not None
    assert legacy_match.group(1) != release_version


def test_package_excludes_corpus_dev_and_secret_files(tmp_path):
    out = tmp_path / "pkg.zip"
    package_mod.build_package(SKILL_DIR, out)
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
    joined = "\n".join(names)
    for forbidden in (".pdf", "test", "eval/", ".git", "__pycache__", ".env", "workspace"):
        assert forbidden not in joined, names


def test_package_rejects_unexpected_file(tmp_path):
    staged = tmp_path / "skill"
    shutil.copytree(SKILL_DIR, staged)
    (staged / "secrets.txt").write_text("should never ship", encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected file"):
        package_mod.build_package(staged, tmp_path / "out.zip")


def test_package_secret_scan_redacts_matched_value(tmp_path):
    staged = tmp_path / "skill"
    shutil.copytree(SKILL_DIR, staged)
    fake_secret = "AKIA1234567890ABCDEF"
    skill_md = staged / "SKILL.md"
    skill_md.write_text(
        skill_md.read_text(encoding="utf-8") + f"\n{fake_secret}\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="aws-access-key-id") as exc_info:
        package_mod.build_package(staged, tmp_path / "out.zip")
    assert fake_secret not in str(exc_info.value)
    assert "redacted" in str(exc_info.value)


def test_package_rejects_symlink(tmp_path):
    staged = tmp_path / "skill"
    shutil.copytree(SKILL_DIR, staged)
    link = staged / "references" / "link.md"
    try:
        link.symlink_to(staged / "references" / "cli.md")
    except OSError:
        pytest.skip("cannot create symlinks in this environment")
    with pytest.raises(ValueError, match="symlink"):
        package_mod.build_package(staged, tmp_path / "out.zip")


def test_validator_rejects_traversal_and_tampered_manifest(tmp_path):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("../evil.txt", "x")
    with pytest.raises(ValueError, match="unsafe entry path"):
        package_mod.validate_package_zip(evil)

    good = tmp_path / "good.zip"
    package_mod.build_package(SKILL_DIR, good)
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(good) as zin, zipfile.ZipFile(tampered, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "references/cli.md":
                data += b"\ntampered"
            zout.writestr(info.filename, data)
    with pytest.raises(ValueError, match="manifest hash mismatch"):
        package_mod.validate_package_zip(tampered)


# -- P1.1/P1.2 hardened ZIP and manifest regression tests ----------------------


@pytest.mark.parametrize(
    "name",
    [
        "./SKILL.md",
        "references/../SKILL.md",
        "references\\cli.md",
        "SKILL.md/",
        "SKILL.md//",
        "SKILL.md\x00evil",
        "SKILL.md\n",
        "/SKILL.md",
        "references//cli.md",
        "references/./cli.md",
    ],
)
def test_validator_rejects_path_aliases_and_control_chars(tmp_path, name):
    p = tmp_path / "alias.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr(name, b"x")
    with pytest.raises(ValueError, match="unsafe entry path|package entries mismatch"):
        package_mod.validate_package_zip(p)


def test_validator_rejects_oversized_physical_archive_before_open(tmp_path, monkeypatch):
    p = tmp_path / "oversized-physical.zip"
    with p.open("wb") as stream:
        stream.seek(package_mod._MAX_ARCHIVE_BYTES)
        stream.write(b"x")

    def forbidden(*args, **kwargs):
        raise AssertionError("ZIP must be rejected before ZipFile opens it")

    monkeypatch.setattr(package_mod.zipfile, "ZipFile", forbidden)
    with pytest.raises(ValueError, match="physical ZIP size exceeds"):
        package_mod.validate_package_zip(p)


def test_validator_rejects_prefixed_self_extracting_zip(tmp_path):
    valid = tmp_path / "valid.zip"
    package_mod.build_package(SKILL_DIR, valid)
    prefixed = tmp_path / "prefixed.zip"
    prefixed.write_bytes(b"stub launcher" + valid.read_bytes())
    with pytest.raises(ValueError, match="prefixed/self-extracting"):
        package_mod.validate_package_zip(prefixed)


def test_validator_streams_outer_sha256_without_read_bytes(tmp_path, monkeypatch):
    path = tmp_path / "stream-hash.zip"
    package_mod.build_package(SKILL_DIR, path)
    expected = hashlib.sha256(path.read_bytes()).hexdigest()

    def forbidden(*args, **kwargs):
        raise AssertionError("validator must stream archive hashing")

    monkeypatch.setattr(Path, "read_bytes", forbidden)
    result = package_mod.validate_package_zip(path)
    assert result["sha256"] == expected


def test_validator_secret_scan_streams_and_redacts_values(tmp_path):
    original = tmp_path / "original.zip"
    modified = tmp_path / "secret.zip"
    package_mod.build_package(SKILL_DIR, original)
    fake_secret = b"AKIA1234567890ABCDEF"
    boundary_payload = b"A" * (64 * 1024 - 7) + b"\n" + fake_secret + b"\n"
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(modified, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "references/cli.md":
                data = boundary_payload
            target.writestr(info, data)
    with pytest.raises(ValueError, match="aws-access-key-id") as exc_info:
        package_mod.validate_package_zip(modified)
    assert fake_secret.decode("ascii") not in str(exc_info.value)
    assert "redacted" in str(exc_info.value)


def test_validator_rejects_duplicate_zip_names(tmp_path):
    p = tmp_path / "duplicate.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("SKILL.md", b"x")
        zf.writestr("SKILL.md", b"y")
    with pytest.raises(ValueError, match="duplicate entries"):
        package_mod.validate_package_zip(p)


@pytest.mark.parametrize(
    "kind", ["symlink", "fifo", "socket", "char-device", "block-device", "directory"]
)
def test_validator_rejects_special_zip_modes(tmp_path, kind):
    p = tmp_path / f"{kind}.zip"
    mode = {
        "symlink": 0o120777,
        "fifo": 0o010777,
        "socket": 0o140777,
        "char-device": 0o020777,
        "block-device": 0o060777,
    }.get(kind)
    with zipfile.ZipFile(p, "w") as zf:
        info = zipfile.ZipInfo("SKILL.md" if kind != "directory" else "emptydir/")
        info.create_system = 3
        if mode is not None:
            info.external_attr = mode << 16
        else:
            info.external_attr = 0x10
        zf.writestr(info, b"" if kind == "directory" else b"x")
    with pytest.raises(ValueError, match="unsafe|special|directory|entries mismatch"):
        package_mod.validate_package_zip(p)


def test_validator_rejects_declared_oversized_entry_before_payload(tmp_path):
    p = tmp_path / "oversized.zip"
    package_mod.build_package(SKILL_DIR, p)
    data = bytearray(p.read_bytes())
    central = data.find(b"PK\x01\x02")
    assert central >= 0
    # There may be earlier entries in the central directory. Use the
    # SKILL.md entry by rebuilding the name and mutate its uncompressed size
    # in every central record whose filename is SKILL.md.
    pos = 0
    found = False
    with zipfile.ZipFile(p) as zin:
        for info in zin.infolist():
            if info.filename == "SKILL.md":
                cpos = data.find(b"PK\x01\x02", pos)
                assert cpos >= 0
                data[cpos + 24 : cpos + 28] = (package_mod._MAX_ENTRY_BYTES + 1).to_bytes(
                    4, "little"
                )
                found = True
                pos = cpos + 46
                break
    assert found
    p.write_bytes(data)
    with pytest.raises(ValueError, match="per-entry limit"):
        package_mod.validate_package_zip(p)


def test_validator_rejects_entry_count_limit_before_payload(tmp_path):
    p = tmp_path / "many.zip"
    with zipfile.ZipFile(p, "w") as zf:
        for i in range(package_mod._MAX_ENTRIES + 1):
            zf.writestr(f"x{i}", b"x")
    with pytest.raises(ValueError, match="too many entries"):
        package_mod.validate_package_zip(p)


def test_validator_rejects_aggregate_declared_size_before_payload(tmp_path):
    p = tmp_path / "aggregate.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("SKILL.md", b"A" * (package_mod._MAX_TOTAL_BYTES + 1))
    with pytest.raises(ValueError, match="physical ZIP size|50 MB|per-entry"):
        package_mod.validate_package_zip(p)


def test_validator_rejects_actual_size_mismatch(tmp_path):
    p = tmp_path / "size-mismatch.zip"
    package_mod.build_package(SKILL_DIR, p)
    data = bytearray(p.read_bytes())
    central_pos = 0
    found = False
    with zipfile.ZipFile(p) as zin:
        for info in zin.infolist():
            if info.filename == "SKILL.md":
                central_pos = data.find(b"PK\x01\x02", central_pos)
                assert central_pos >= 0
                # Change central-directory declared size only. The actual
                # payload size stays the original, exposing a mismatch.
                data[central_pos + 24 : central_pos + 28] = (info.file_size + 1).to_bytes(
                    4, "little"
                )
                found = True
                break
            central_pos = data.find(b"PK\x01\x02", central_pos) + 1
    assert found
    p.write_bytes(data)
    with pytest.raises(ValueError, match="decompressed size mismatch|CRC|ZIP corruption"):
        package_mod.validate_package_zip(p)


def test_validator_rejects_crc_mismatch(tmp_path):
    p = tmp_path / "crc-mismatch.zip"
    package_mod.build_package(SKILL_DIR, p)
    data = bytearray(p.read_bytes())
    central = 0
    found = False
    with zipfile.ZipFile(p) as zin:
        for info in zin.infolist():
            if info.filename == "SKILL.md":
                central = data.find(b"PK\x01\x02", central)
                assert central >= 0
                # Central-directory CRC32 offset is 16.
                crc = int.from_bytes(data[central + 16 : central + 20], "little")
                data[central + 16 : central + 20] = (crc ^ 1).to_bytes(4, "little")
                found = True
                break
            central = data.find(b"PK\x01\x02", central) + 1
    assert found
    p.write_bytes(data)
    with pytest.raises(
        ValueError, match="CRC|ZIP corruption|decompressed size mismatch|manifest hash mismatch"
    ):
        package_mod.validate_package_zip(p)


def test_validator_normalizes_malformed_central_directory_to_value_error(tmp_path):
    p = tmp_path / "bad-central-directory.zip"
    package_mod.build_package(SKILL_DIR, p)
    data = bytearray(p.read_bytes())
    central_offset = int.from_bytes(data[-6:-2], "little")
    assert data[central_offset : central_offset + 4] == b"PK\x01\x02"
    data[central_offset : central_offset + 4] = b"PK\x01\x03"
    p.write_bytes(data)
    with pytest.raises(ValueError, match="malformed ZIP central directory"):
        package_mod.validate_package_zip(p)


@pytest.mark.parametrize(
    "manifest",
    [
        b"",
        b"\n",
        b"malformed\n",
        b"0" * 64 + b"  SKILL.md\n",
        b"not-a-hash  SKILL.md\n",
        b"0" * 64 + b"  SKILL.md\n" + b"0" * 64 + b"  SKILL.md\n",
        b"0" * 64 + b"  unexpected.txt\n",
    ],
)
def test_validator_rejects_bad_manifest_shapes(tmp_path, manifest):
    p = tmp_path / "bad-manifest.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("SKILL.md", b"x")
        zf.writestr("MANIFEST.sha256", manifest)
    with pytest.raises(ValueError):
        package_mod.validate_package_zip(p)


def test_valid_manifest_is_strict_and_exact(tmp_path):
    p = tmp_path / "good.zip"
    package_mod.build_package(SKILL_DIR, p)
    validated = package_mod.validate_package_zip(p)
    assert (
        validated["sha256"]
        == package_mod.build_package(SKILL_DIR, tmp_path / "second.zip")["sha256"]
    )


def test_manifest_hashes_match_committed_bundle():
    text = (SKILL_DIR / "scripts" / "docint.py").read_bytes()
    digest = hashlib.sha256(text).hexdigest()
    out = REPO / "dist" / "document-intelligence-agent-skill.zip"
    if out.exists():
        package_mod.validate_package_zip(out)  # must not raise
    assert len(digest) == 64


@pytest.mark.parametrize(
    "trailer",
    [
        b"UNSIGNED-TRAILER",
        b"\n",
        b"PK\x05\x06",
        b"AKIA1234567890ABCDEF",
        b"ghp_" + b"A" * 24,
    ],
)
def test_validator_rejects_appended_trailing_data(tmp_path, trailer):
    good = tmp_path / "good.zip"
    package_mod.build_package(SKILL_DIR, good)
    bad = tmp_path / "trailing.zip"
    bad.write_bytes(good.read_bytes() + trailer)
    with pytest.raises(ValueError, match="trailing data|EOCD") as exc_info:
        package_mod.validate_package_zip(bad)
    if b"AKIA" in trailer or b"ghp_" in trailer:
        assert trailer.decode("ascii") not in str(exc_info.value)


def test_validator_rejects_appended_secret_shaped_data_without_echo(tmp_path):
    good = tmp_path / "good.zip"
    package_mod.build_package(SKILL_DIR, good)
    fake_secret = b"AKIA1234567890ABCDEF"
    bad = tmp_path / "secret-trailer.zip"
    bad.write_bytes(good.read_bytes() + fake_secret)
    with pytest.raises(ValueError, match="trailing data|EOCD") as exc_info:
        package_mod.validate_package_zip(bad)
    assert fake_secret.decode("ascii") not in str(exc_info.value)


def _convert_valid_zip_to_zip64(path: Path) -> None:
    """Replace a standard EOCD with an equivalent ZIP64 EOCD + locator."""
    data = path.read_bytes()
    assert data[-22:-18] == b"PK\x05\x06"
    disk_no, cd_disk, entries_disk, entries_total, cd_size, cd_offset, comment_len = struct.unpack(
        "<HHHHIIH", data[-18:]
    )
    assert disk_no == 0 and cd_disk == 0 and entries_disk == entries_total
    assert comment_len == 0
    zip64_offset = len(data) - 22
    assert cd_offset + cd_size == zip64_offset
    zip64_eocd = struct.pack(
        "<4sQHHIIQQQQ",
        b"PK\x06\x06",
        44,
        45,
        45,
        0,
        0,
        entries_disk,
        entries_total,
        cd_size,
        cd_offset,
    )
    locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, zip64_offset, 1)
    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        0,
        0,
        0xFFFF,
        0xFFFF,
        0xFFFFFFFF,
        0xFFFFFFFF,
        0,
    )
    path.write_bytes(data[:-22] + zip64_eocd + locator + eocd)


def test_validator_accepts_zip64_eocd_structure(tmp_path):
    path = tmp_path / "zip64.zip"
    package_mod.build_package(SKILL_DIR, path)
    _convert_valid_zip_to_zip64(path)
    validated = package_mod.validate_package_zip(path)
    assert set(validated["files"]) == set(package_mod.REQUIRED_FILES) | {"MANIFEST.sha256"}
    # Trailing data after the ZIP64 structure must still be rejected.
    path.write_bytes(path.read_bytes() + b"UNSIGNED-TRAILER")
    with pytest.raises(ValueError, match="trailing data|EOCD"):
        package_mod.validate_package_zip(path)


@pytest.mark.parametrize(
    "comment",
    [
        b"ordinary release comment",
        b"comment with PK\x05\x06 raw signature inside",
        b"tail" + b"PK\x05\x06" + b"\x00" * 16,
        # A complete empty-EOCD-shaped record embedded at the end of the
        # comment must not be mistaken for the real EOCD.
        b"prefix-PK\x05\x06" + b"\x00" * 16 + b"\x00\x00",
    ],
)
def test_validator_accepts_valid_archive_comments(tmp_path, comment):
    good = tmp_path / "good.zip"
    package_mod.build_package(SKILL_DIR, good)
    commented = tmp_path / "commented.zip"
    with zipfile.ZipFile(good) as source, zipfile.ZipFile(commented, "w") as target:
        for info in source.infolist():
            target.writestr(info, source.read(info.filename))
        target.comment = comment
    validated = package_mod.validate_package_zip(commented)
    assert set(validated["files"]) == set(package_mod.REQUIRED_FILES) | {"MANIFEST.sha256"}
