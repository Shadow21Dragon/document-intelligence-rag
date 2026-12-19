"""Deterministic single-file bundler for the docint package (M4 step 1).

Concatenates the ``src/docint`` modules in dependency order into one
self-contained script (``skill/scripts/docint.py``) so the skill can run
wherever Python, packaging, and pypdf are available, with no docint package
installation:

- intra-package relative imports are dropped (all names share one
  namespace; duplicate module-global definitions fail the build unless the
  AST-identical ``_invalid`` helper shared by safety/report, and nested or
  conditional duplicate definitions are rejected rather than rewritten);
- ``from __future__ import annotations`` is emitted once at the top;
- the extraction worker spawn ``"-m", "docint.extract"`` is rewritten to
  ``__file__, "--docint-extract-worker"`` and the bundle's ``__main__``
  guard dispatches to the worker entry point — JSON/base64 IPC is
  unchanged, still no pickle;
- output contains no timestamps or host paths, so identical sources
  produce byte-identical bundles (verified by test).
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SRC = REPO_ROOT / "src" / "docint"
DEFAULT_OUT = REPO_ROOT / "skill" / "scripts" / "docint.py"

MODULE_ORDER = [
    "errors",
    "safety",
    "chunk",
    "extract",
    "evidence",
    "search",
    "store",
    "ingest",
    "compare",
    "verify",
    "report",
    "runtime",
    "doctor",
    "cli",
]
_ALLOWED_DUPLICATES = {"_invalid", "_TOKEN_RE"}
_WORKER_SPAWN = '"-m", "docint.extract"'
_WORKER_SPAWN_BUNDLED = '__file__, "--docint-extract-worker"'

# Explicit source-module allowlist for the runtime bundle.  __main__.py is
# intentionally not bundled: it is a package launcher, while this bundle
# provides its own __main__ guard in build_bundle_bytes().
# __main__.py is a legitimate package-only launcher and is represented by
# the bundle's own final guard; it is not concatenated as runtime module code.
_ALLOWED_SOURCE_MODULES = frozenset(MODULE_ORDER) | frozenset({"__main__"})
_ALLOWED_THIRD_PARTY_IMPORTS = frozenset({"packaging", "pypdf"})
_FORBIDDEN_IMPORTS = frozenset(
    {
        "pickle",
        "cPickle",
        "marshal",
        "shelve",
        "dill",
        "socket",
        "ssl",
        "urllib",
        "urllib3",
        "requests",
        "http",
        "httpx",
        "aiohttp",
        "ftplib",
        "smtplib",
        "telnetlib",
        "xmlrpc",
        "importlib",
        "ctypes",
        "webbrowser",
    }
)
_FORBIDDEN_CALL_NAMES = frozenset({"eval", "exec", "compile", "__import__", "input"})
_FORBIDDEN_QUALIFIED_CALLS = frozenset(
    {
        "builtins.eval",
        "builtins.exec",
        "builtins.compile",
        "builtins.__import__",
        "importlib.import_module",
        "importlib.util.find_spec",
        "os.system",
        "os.popen",
        "os.startfile",
        "subprocess.Popen",
        "subprocess.call",
        "subprocess.run",
        "subprocess.check_call",
        "subprocess.check_output",
        "asyncio.create_subprocess_exec",
        "asyncio.create_subprocess_shell",
    }
)
_SENSITIVE_MODULES = frozenset({"builtins", "os", "subprocess"})
_FORBIDDEN_BUILTIN_ATTRIBUTES = _FORBIDDEN_CALL_NAMES | {"__dict__"}
_FORBIDDEN_OS_ATTRIBUTES = frozenset(
    {
        "system",
        "popen",
        "startfile",
        "fork",
        "forkpty",
        "posix_spawn",
        "posix_spawnp",
        "__dict__",
    }
)
_FORBIDDEN_SUBPROCESS_ATTRIBUTES = frozenset(
    {
        "Popen",
        "call",
        "run",
        "check_call",
        "check_output",
        "getoutput",
        "getstatusoutput",
        "__dict__",
    }
)


def _sensitive_module(name: str) -> str | None:
    if name == "__builtins__":
        return "builtins"
    return name if name in _SENSITIVE_MODULES else None


def _reflective_access_kind(base: str, attr: str) -> str | None:
    """Classify an attribute of a sensitive module, if it is forbidden."""
    if base == "builtins":
        return "builtins" if attr in _FORBIDDEN_BUILTIN_ATTRIBUTES else None
    if base == "os":
        if attr in _FORBIDDEN_OS_ATTRIBUTES or attr.startswith(("exec", "spawn")):
            return "process"
        return None
    if base == "subprocess":
        return "process" if attr in _FORBIDDEN_SUBPROCESS_ATTRIBUTES else None
    return None


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _validate_source_tree(src_dir: Path) -> None:
    """Require an exact recursive Python-source path set."""
    if not src_dir.is_dir():
        raise ValueError(f"source directory not found: {src_dir}")
    allowed_paths = {f"{name}.py" for name in _ALLOWED_SOURCE_MODULES} | {"__init__.py"}
    actual_paths = {path.relative_to(src_dir).as_posix() for path in src_dir.rglob("*.py")}
    missing = sorted(allowed_paths - actual_paths)
    unexpected = sorted(actual_paths - allowed_paths)
    if missing:
        raise ValueError(f"missing required runtime source modules: {', '.join(missing)}")
    if unexpected:
        raise ValueError(f"unexpected runtime Python source modules: {', '.join(unexpected)}")
    for path in sorted(src_dir.rglob("*.py")):
        module = path.relative_to(src_dir).as_posix()
        _validate_source_ast(module.removesuffix(".py"), path.read_text(encoding="utf-8"))


def _validate_source_ast(module: str, source: str) -> None:
    """Build-time static AST policy; not a runtime sandbox.

    Blocks the explicitly covered import/call/reflective patterns, with one
    scoped extraction-worker exception. Reflection via ``vars``,
    ``__getattribute__``, ``sys.modules``, or ``globals`` may bypass static
    checks.
    """
    tree = ast.parse(source, filename=f"{module}.py")
    aliases: dict[str, str] = {}

    # Resolve import aliases so `from subprocess import Popen as P` and
    # `import subprocess as sp` receive the same checks as direct names.
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound_name = alias.asname or alias.name.split(".")[0]
                target_name = alias.name if alias.asname else alias.name.split(".")[0]
                aliases[bound_name] = target_name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                bound_name = alias.asname or alias.name
                aliases[bound_name] = f"{node.module}.{alias.name}"

    def resolved_name(node: ast.AST) -> str:
        raw = _dotted_name(node)
        head, dot, tail = raw.partition(".")
        target = aliases.get(head, head)
        return f"{target}.{tail}" if dot else target

    # Follow simple function aliases as well as import aliases, e.g.
    # `launch = os.execv; launch(...)`. Iterate to resolve alias chains.
    for _ in range(len(aliases) + len(tree.body) + 1):
        changed = False
        for node in ast.walk(tree):
            value = None
            targets = []
            if isinstance(node, ast.Assign):
                value = node.value
                targets = [target for target in node.targets if isinstance(target, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                value = node.value
                targets = [node.target]
            if value is None or not isinstance(value, (ast.Name, ast.Attribute)):
                continue
            resolved = resolved_name(value)
            if not resolved:
                continue
            for target in targets:
                if aliases.get(target.id) != resolved:
                    aliases[target.id] = resolved
                    changed = True
        if not changed:
            break

    def raise_reflective(kind: str, api: str, access: str) -> None:
        if kind == "builtins":
            raise ValueError(
                f"forbidden call {api!r} via reflective {access} in runtime module {module}.py"
            )
        raise ValueError(
            f"unsafe process/network call {api!r} via reflective {access} "
            f"in runtime module {module}.py"
        )

    def check_reflective_attr(base_name: str, attr: str, access: str) -> None:
        base = _sensitive_module(base_name)
        if base is None:
            return
        kind = _reflective_access_kind(base, attr)
        if kind is not None:
            raise_reflective(kind, f"{base_name}.{attr}", access)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue  # intra-package import is legitimate and stripped by bundler
            roots = [] if not node.module else [node.module.split(".")[0]]
        else:
            roots = []

        for root in roots:
            if root in _FORBIDDEN_IMPORTS:
                raise ValueError(f"forbidden import {root!r} in runtime module {module}.py")
            if root not in sys.stdlib_module_names and root not in _ALLOWED_THIRD_PARTY_IMPORTS:
                raise ValueError(
                    f"unexpected dependency import {root!r} in runtime module {module}.py"
                )

        if isinstance(node, ast.Call):
            name = resolved_name(node.func)
            if name in {"getattr", "builtins.getattr"} and len(node.args) >= 2:
                base_name = resolved_name(node.args[0])
                base = _sensitive_module(base_name)
                if base is not None:
                    attr_node = node.args[1]
                    if isinstance(attr_node, ast.Constant) and isinstance(attr_node.value, str):
                        check_reflective_attr(base_name, attr_node.value, "getattr")
                    else:
                        kind = "builtins" if base == "builtins" else "process"
                        raise_reflective(kind, f"{base_name}.<dynamic>", "getattr")
            if name in _FORBIDDEN_CALL_NAMES or name in {
                "builtins.eval",
                "builtins.exec",
                "builtins.compile",
                "builtins.__import__",
            }:
                raise ValueError(f"forbidden call {name!r} in runtime module {module}.py")
            if name.startswith(("os.exec", "os.spawn")) or name in _FORBIDDEN_QUALIFIED_CALLS:
                # The PDF extraction worker is the sole subprocess exception.
                if name != "subprocess.run" or module != "extract":
                    raise ValueError(
                        f"unsafe process/network call {name!r} in runtime module {module}.py"
                    )
                if not node.args or not isinstance(node.args[0], ast.List):
                    raise ValueError("subprocess.run in extract.py must use an argv list")
                for kw in node.keywords:
                    if kw.arg == "shell" and not (
                        isinstance(kw.value, ast.Constant) and kw.value.value is False
                    ):
                        raise ValueError(
                            "subprocess.run in extract.py must not enable or dynamically set shell"
                        )
                    if kw.arg is None:
                        raise ValueError(
                            "subprocess.run in extract.py must not use dynamic **kwargs"
                        )
        elif isinstance(node, ast.Subscript):
            value_name = resolved_name(node.value)
            base_name = None
            if value_name.endswith(".__dict__"):
                base_name = value_name[: -len(".__dict__")]
            elif _sensitive_module(value_name) is not None:
                base_name = value_name
            base = _sensitive_module(base_name) if base_name is not None else None
            if base_name is not None and base is not None:
                slice_node = node.slice
                if isinstance(slice_node, ast.Constant) and isinstance(slice_node.value, str):
                    check_reflective_attr(base_name, slice_node.value, "subscript")
                else:
                    kind = "builtins" if base == "builtins" else "process"
                    raise_reflective(kind, f"{base_name}.<dynamic>", "subscript")
        elif isinstance(node, ast.Attribute):
            name = resolved_name(node)
            base_name, dot, attr = name.rpartition(".")
            if dot:
                base = _sensitive_module(base_name)
                if base is not None:
                    kind = _reflective_access_kind(base, attr)
                    if kind is not None:
                        if name == "subprocess.run" and module == "extract":
                            continue
                        raise_reflective(kind, name, "attribute")


class _DefinitionOccurrence:
    __slots__ = ("conditional", "normalized")

    def __init__(self, normalized: str, conditional: bool) -> None:
        self.normalized = normalized
        self.conditional = conditional


def _module_level_definitions(source: str) -> dict[str, list[_DefinitionOccurrence]]:
    """Map module-global names to every binding occurrence's normalized AST.

    Walks module-level control-flow statements because definitions inside
    ``if``/``try``/``with``/loops/``match`` still bind module globals when
    executed. It does not descend into function or class bodies, whose
    definitions bind locals, class attributes, or nested scopes rather than
    module globals.
    """
    tree = ast.parse(source)
    definitions: dict[str, list[_DefinitionOccurrence]] = {}

    def record(name: str, node: ast.AST, *, conditional: bool) -> None:
        normalized = ast.dump(node, annotate_fields=True, include_attributes=False)
        definitions.setdefault(name, []).append(
            _DefinitionOccurrence(normalized=normalized, conditional=conditional)
        )

    def visit_statements(statements: list[ast.stmt], *, conditional: bool) -> None:
        for node in statements:
            names: list[str] = []
            is_binding_statement = False
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names = [node.name]
                is_binding_statement = True
            elif isinstance(node, ast.Assign):
                names = [target.id for target in node.targets if isinstance(target, ast.Name)]
                is_binding_statement = bool(names)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names = [node.target.id]
                is_binding_statement = True
            if is_binding_statement:
                for name in names:
                    record(name, node, conditional=conditional)
                continue

            # Module-scope compound statements can bind globals when their
            # branches execute. Mark their child definitions conditional so
            # duplicate handling never attempts an unsafe source rewrite.
            if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                visit_statements(node.body, conditional=True)
                visit_statements(node.orelse, conditional=True)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                visit_statements(node.body, conditional=True)
            elif isinstance(node, ast.Try) or (
                hasattr(ast, "TryStar") and isinstance(node, ast.TryStar)
            ):
                visit_statements(node.body, conditional=True)
                for handler in node.handlers:
                    visit_statements(handler.body, conditional=True)
                visit_statements(node.orelse, conditional=True)
                visit_statements(node.finalbody, conditional=True)
            elif isinstance(node, ast.Match):
                for case in node.cases:
                    visit_statements(case.body, conditional=True)

    visit_statements(tree.body, conditional=False)
    return definitions


def _strip_relative_imports(lines: list[str]) -> list[str]:
    """Remove logical lines that are intra-package (``from .``) or
    ``__future__`` imports, honouring parenthesised multi-line imports."""
    out: list[str] = []
    buffer: list[str] | None = None
    depth = 0
    for line in lines:
        if buffer is not None:
            buffer.append(line)
            depth += line.count("(") - line.count(")")
            if depth <= 0:
                buffer = None
            continue
        stripped = line.lstrip()
        if stripped.startswith(("from .", "from __future__")):
            depth = line.count("(") - line.count(")")
            if depth > 0:
                buffer = [line]
            continue
        out.append(line)
    return out


def _drop_duplicate_block(lines: list[str], name: str, *, keep_first: bool = False) -> list[str]:
    """Drop duplicate top-level ``def name``/``name = ...`` blocks."""
    out: list[str] = []
    skipping_def = False
    skipping_assign_depth: int | None = None
    kept_first = not keep_first
    for line in lines:
        if skipping_assign_depth is not None:
            skipping_assign_depth += line.count("(") - line.count(")")
            if skipping_assign_depth <= 0:
                skipping_assign_depth = None
            continue
        if skipping_def:
            if not line or line[0].isspace():
                continue
            skipping_def = False
            # Re-inspect this top-level line below (it may be another
            # duplicate definition or an unrelated statement).
        if re.match(rf"def {re.escape(name)}\b", line):
            if not kept_first:
                kept_first = True
                out.append(line)
                continue
            skipping_def = True
            continue
        if re.match(rf"{re.escape(name)}\s*[:=]", line):
            if not kept_first:
                kept_first = True
                out.append(line)
                continue
            depth = line.count("(") - line.count(")")
            if depth > 0:
                skipping_assign_depth = depth
            continue
        out.append(line)
    return out


def _module_body(source: str, module: str) -> str:
    lines = source.splitlines()
    lines = _strip_relative_imports(lines)
    if module == "extract":
        # The package module's own __main__ guard would fire mid-file in
        # the bundle; the bundle guard at the end dispatches instead.
        cut = next(
            (i for i, line in enumerate(lines) if line.startswith('if __name__ == "__main__":')),
            len(lines),
        )
        lines = lines[:cut]
    text = "\n".join(lines)
    text = text.replace(_WORKER_SPAWN, _WORKER_SPAWN_BUNDLED)
    return text.strip("\n")


def build_bundle_bytes(src_dir: Path = DEFAULT_SRC) -> bytes:
    version_match = re.search(
        r'__version__ = "([^"]+)"', (src_dir / "__init__.py").read_text(encoding="utf-8")
    )
    version = version_match.group(1) if version_match else "unknown"

    _validate_source_tree(src_dir)

    sections: list[str] = []
    seen: dict[str, str] = {}
    seen_definitions: dict[str, _DefinitionOccurrence] = {}
    for module in MODULE_ORDER:
        source = (src_dir / f"{module}.py").read_text(encoding="utf-8")
        definitions = _module_level_definitions(source)
        names = set(definitions)
        cross_duplicates = {n for n in names if n in seen}
        internal_duplicates = {n for n, values in definitions.items() if len(values) > 1}
        duplicates = cross_duplicates | internal_duplicates
        unexpected = duplicates - _ALLOWED_DUPLICATES
        if unexpected:
            first = min(unexpected)
            raise ValueError(
                f"duplicate top-level names {sorted(unexpected)} from {module}.py "
                f"(already defined by {seen.get(first, module)}.py); "
                "rename one or add an explicit allowlist entry with identical AST."
            )
        for name in sorted(duplicates & _ALLOWED_DUPLICATES):
            occurrences = definitions[name]
            canonical = seen_definitions.get(name)
            normalized_canonical = (
                canonical.normalized if canonical is not None else occurrences[0].normalized
            )
            for occurrence in occurrences:
                if occurrence.normalized != normalized_canonical:
                    raise ValueError(
                        f"allowed duplicate definition {name!r} differs between "
                        f"{seen.get(name, module)}.py and {module}.py"
                    )
            conditional = (canonical is not None and canonical.conditional) or any(
                occurrence.conditional for occurrence in occurrences
            )
            if conditional:
                raise ValueError(
                    f"conditional or nested duplicate definition {name!r} cannot be safely "
                    f"deduplicated between {seen.get(name, module)}.py and {module}.py"
                )
            if name not in seen_definitions:
                seen_definitions[name] = _DefinitionOccurrence(
                    normalized=normalized_canonical, conditional=False
                )
        for name, occurrences in definitions.items():
            seen.setdefault(name, module)
            seen_definitions.setdefault(name, occurrences[0])
        body_lines = _module_body(source, module).splitlines()
        for allowed in sorted(duplicates & _ALLOWED_DUPLICATES):
            body_lines = _drop_duplicate_block(
                body_lines, allowed, keep_first=allowed not in cross_duplicates
            )
        body = "\n".join(body_lines).strip("\n")
        sections.append(f"# ===== docint/{module}.py =====\n{body}")

    header = (
        "#!/usr/bin/env python3\n"
        '"""docint -- local-first document intelligence agent (single-file bundle).\n'
        "\n"
        "Generated by build/bundle.py from src/docint; do not edit by hand.\n"
        "Requires Python 3.11 or 3.12, packaging, and pypdf. Contains no network modules "
        "or calls (build-time static policy; not an OS-level network sandbox).\n"
        '"""\n'
        "\n"
        "from __future__ import annotations\n"
    )
    guard = (
        f"\n# Bundle version: docint {version}\n"
        'if __name__ == "__main__":\n'
        '    if sys.argv[1:2] == ["--docint-extract-worker"]:\n'
        "        raise SystemExit(_child_main())\n"
        "    raise SystemExit(main())\n"
    )
    return (header + "\n\n".join(sections) + "\n" + guard).encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    src = Path(argv[argv.index("--src") + 1]) if "--src" in argv else DEFAULT_SRC
    out = Path(argv[argv.index("--out") + 1]) if "--out" in argv else DEFAULT_OUT
    data = build_bundle_bytes(src)
    compile(data.decode("utf-8"), str(out), "exec")  # fail fast on transform errors
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    import hashlib

    print(f"wrote {out} bytes={len(data)} sha256={hashlib.sha256(data).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
