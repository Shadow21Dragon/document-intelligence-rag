"""Stateless JSON CLI (M1 step 4, M2): doctor / ingest / list /
remove / purge / search / passage / compare / verify / report.

Contract
--------
- Stdout carries exactly one JSON envelope per invocation:
  ``{"ok", "schema": "docint/1", "command", "data"?, "error"?,
  "warnings", "elapsed_ms"}``. Logs/human errors go to stderr only.
- Exit codes come from ``errors.py``: 0 ok, 2 bad arguments,
  3 data/user error, 4 environment, 5 internal.
- Global flags precede the command (also accepted after it):
  ``--workspace DIR`` (default ``./.docint``), ``--collection NAME``
  (default ``default``; used by ``ingest`` and ``list``).
- ``doctor`` is the one command whose envelope ``ok`` mirrors workspace
  health (``data.ok``) rather than merely "diagnostics produced"; its
  exit code is 0 when healthy, 4 when not, and the full checks are
  always in ``data``.
- Partial ingest/remove failures return ``ok: false`` with the per-item
  results still present in ``data`` and the first failure summarised in
  ``error`` (exit 3).
- Arguments (IDs, collection, paths, workspace) are validated before
  the workspace is opened, so invalid calls have no side effects.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .compare import compare_documents
from .doctor import run_doctor
from .errors import DocintError, ErrorCode
from .ingest import ingest_paths
from .report import build_report, validate_report_structure
from .runtime import dependency_status
from .safety import (
    Limits,
    resolve_input_file,
    resolve_workspace,
    validate_collection,
    validate_doc_id,
)
from .search import get_passage, parse_page_spec, search_documents
from .store import Workspace
from .verify import verify_citations

SCHEMA = "docint/1"
COMMANDS = (
    "doctor",
    "ingest",
    "list",
    "remove",
    "purge",
    "search",
    "passage",
    "compare",
    "verify",
    "report",
)
_VERIFY_INPUT_MAX_BYTES = 5 * 1024 * 1024


def _envelope(command: str, *, ok: bool, data=None, error=None, elapsed_ms: int = 0) -> dict:
    payload: dict = {"ok": ok, "schema": SCHEMA, "command": command}
    if data is not None:
        payload["data"] = data
    if error is not None:
        payload["error"] = error
    payload["warnings"] = []
    payload["elapsed_ms"] = elapsed_ms
    return payload


def _emit(payload: dict, *, stderr_line: str | None = None) -> None:
    print(json.dumps(payload))
    if stderr_line:
        print(stderr_line, file=sys.stderr)


class _JsonArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that reports usage errors as JSON on stdout."""

    docint_command = "docint"

    def error(self, message: str) -> None:
        payload = _envelope(
            self.docint_command,
            ok=False,
            error={"code": "INVALID_ARGUMENT", "message": message, "retryable": False},
        )
        _emit(payload, stderr_line=f"docint: INVALID_ARGUMENT: {message}")
        self.print_usage(sys.stderr)
        raise SystemExit(2)


def _build_parser() -> argparse.ArgumentParser:
    common = _JsonArgumentParser(add_help=False)
    common.add_argument("--workspace", default=argparse.SUPPRESS)
    common.add_argument("--collection", default=argparse.SUPPRESS)

    parser = _JsonArgumentParser(
        prog="docint",
        description="Local-first document intelligence agent (lexical retrieval, no network).",
    )
    parser.add_argument(
        "--workspace", default=".docint", help="workspace directory (default: ./.docint)"
    )
    parser.add_argument(
        "--collection", default="default", help="collection name (default: default)"
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND", parser_class=_JsonArgumentParser)
    sub.required = False

    def add(name: str, **kwargs) -> argparse.ArgumentParser:
        subparser = sub.add_parser(name, parents=[common], **kwargs)
        subparser.docint_command = name  # type: ignore[attr-defined]
        return subparser

    doctor = add("doctor", help="report environment and workspace health")
    doctor.add_argument(
        "--selftest", action="store_true", help="ingest a built-in sample PDF end-to-end"
    )

    ingest = add("ingest", help="ingest PDF files into the workspace")
    ingest.add_argument("paths", nargs="+", metavar="PATH")
    ingest.add_argument(
        "--follow-symlinks", action="store_true", help="allow symlinked input files"
    )

    list_cmd = add("list", help="list documents in the selected collection")
    list_cmd.add_argument("--doc", metavar="DOC_ID", help="show one document instead of the list")

    remove = add("remove", help="remove documents by ID")
    remove.add_argument("doc_ids", nargs="+", metavar="DOC_ID")

    purge = add("purge", help="delete all indexed data from the workspace (requires --all)")
    purge.add_argument("--all", action="store_true", help="confirm deleting every document")

    search = add("search", help="BM25 lexical search over the shared index (not semantic)")
    search.add_argument(
        "--query",
        action="append",
        required=True,
        metavar="Q",
        help="keyword query; repeat for 2-4 agent-expanded queries",
    )
    search.add_argument(
        "--docs", metavar="ID,ID", help="comma-separated document IDs to restrict to"
    )
    search.add_argument("--top-k", type=int, default=8, metavar="N")
    search.add_argument("--per-doc-max", type=int, default=3, metavar="N")

    passage = add("passage", help="fetch exact stored page text for one document")
    passage.add_argument("--doc", required=True, metavar="DOC_ID")
    passage.add_argument("--pages", required=True, metavar="SPEC", help="e.g. 1-3,5")
    passage.add_argument("--max-chars", type=int, default=12000, metavar="N")

    compare = add("compare", help="align BM25 retrieval and numeric facts across documents")
    compare.add_argument(
        "--docs", required=True, metavar="ID,ID", help="comma-separated document IDs (2+)"
    )
    compare.add_argument("--query", action="append", required=True, metavar="Q")
    compare.add_argument("--top-k", type=int, default=3, metavar="N", help="passages per document")

    verify = add("verify", help="strictly verify verbatim citations from a JSON file")
    verify.add_argument(
        "--input",
        required=True,
        metavar="FILE",
        help='JSON file: {"claims": [{"doc": id-or-name, "page": N, "quote": "..."}]}',
    )

    report = add("report", help="validate, re-verify and render an agent-authored report")
    report.add_argument(
        "--input", required=True, metavar="FILE", help="report JSON file (see docs/CLI.md)"
    )
    report.add_argument("--format", choices=("json", "md"), default="json")
    report.add_argument(
        "--out",
        metavar="FILE",
        help="also write the rendered report to FILE (cwd/workspace only)",
    )
    report.add_argument("--force", action="store_true", help="overwrite --out file if it exists")
    report.add_argument(
        "--allow-unverified",
        action="store_true",
        help="render even when citations fail verification (visibly marked)",
    )
    return parser


def _open_workspace(args: argparse.Namespace) -> Workspace:
    return Workspace.open(resolve_workspace(args.workspace))


def _cmd_doctor(args):
    data = run_doctor(args.workspace, selftest=args.selftest)
    return (0 if data["ok"] else 4), data, None, bool(data["ok"])


def _cmd_ingest(args):
    validate_collection(args.collection)
    limits = Limits()
    with _open_workspace(args) as ws:
        results = ingest_paths(
            ws, list(args.paths), args.collection, limits, follow_symlinks=args.follow_symlinks
        )
        data = {"collection": args.collection, "results": results, "counts": ws.counts()}
    failures = [r for r in results if r["status"] == "error"]
    if failures:
        first = failures[0]
        error = {
            "code": first["code"],
            "message": f"{len(failures)} of {len(results)} file(s) failed to ingest.",
            "retryable": False,
        }
        return 3, data, error, False
    return 0, data, None, True


def _cmd_list(args):
    validate_collection(args.collection)
    if args.doc is not None:
        validate_doc_id(args.doc)
    with _open_workspace(args) as ws:
        if args.doc is not None:
            data = {"collection": args.collection, "document": ws.get_document(args.doc)}
        else:
            data = {
                "collection": args.collection,
                "documents": ws.list_documents(args.collection),
            }
    return 0, data, None, True


def _cmd_remove(args):
    doc_ids = [validate_doc_id(doc_id) for doc_id in args.doc_ids]
    removed: list[str] = []
    missing: list[str] = []
    with _open_workspace(args) as ws:
        for doc_id in doc_ids:
            (removed if ws.remove_document(doc_id) else missing).append(doc_id)
    data = {"removed": removed, "missing": missing}
    if missing:
        shown = ", ".join(missing[:3])
        suffix = "…" if len(missing) > 3 else ""
        error = {
            "code": "UNKNOWN_DOC",
            "message": f"Unknown document id(s): {shown}{suffix}",
            "retryable": False,
        }
        return 3, data, error, False
    return 0, data, None, True


def _cmd_purge(args):
    if not args.all:
        raise DocintError(
            ErrorCode.INVALID_ARGUMENT, "purge requires --all to confirm deleting every document."
        )
    with _open_workspace(args) as ws:
        purged = ws.purge()
        data = {"purged": purged, "counts": ws.counts()}
    return 0, data, None, True


def _cmd_search(args):
    validate_collection(args.collection)
    if not 1 <= args.top_k <= 50:
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "top_k must be between 1 and 50.")
    if not 1 <= args.per_doc_max <= 20:
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "per_doc_max must be between 1 and 20.")
    doc_ids = None
    if args.docs:
        doc_ids = [part.strip() for part in args.docs.split(",") if part.strip()]
        if not doc_ids:
            raise DocintError(
                ErrorCode.INVALID_ARGUMENT, "--docs must list at least one document id."
            )
        doc_ids = [validate_doc_id(doc_id) for doc_id in doc_ids]
    with _open_workspace(args) as ws:
        if doc_ids:
            for doc_id in doc_ids:
                ws.get_document(doc_id)  # UNKNOWN_DOC if any ID is not indexed
        data = search_documents(
            ws,
            list(args.query),
            collection=args.collection,
            doc_ids=doc_ids,
            top_k=args.top_k,
            per_doc_max=args.per_doc_max,
        )
    return 0, data, None, True


def _cmd_passage(args):
    validate_doc_id(args.doc)
    if args.max_chars < 1:
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "max-chars must be >= 1.")
    page_numbers = parse_page_spec(args.pages)
    with _open_workspace(args) as ws:
        data = get_passage(ws, args.doc, page_numbers, max_chars=args.max_chars)
    return 0, data, None, True


def _parse_doc_list(raw: str) -> list[str]:
    doc_ids = [part.strip() for part in raw.split(",") if part.strip()]
    validated = [validate_doc_id(doc_id) for doc_id in doc_ids]
    distinct = list(dict.fromkeys(validated))
    if len(distinct) < 2:
        raise DocintError(
            ErrorCode.INVALID_ARGUMENT, "at least two distinct document IDs are required."
        )
    return distinct


def _cmd_compare(args):
    if not 1 <= args.top_k <= 10:
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "top-k must be between 1 and 10.")
    doc_ids = _parse_doc_list(args.docs)
    with _open_workspace(args) as ws:
        data = compare_documents(ws, doc_ids, list(args.query), top_k_per_doc=args.top_k)
    return 0, data, None, True


def _load_json_file(raw_path, *, what: str):
    """Resolve + read + JSON-parse a local input file (no workspace access)."""
    resolved = resolve_input_file(raw_path)
    raw = resolved.read_bytes()
    if len(raw) > _VERIFY_INPUT_MAX_BYTES:
        raise DocintError(ErrorCode.INVALID_ARGUMENT, f"{what} input file exceeds the 5 MB limit.")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise DocintError(
            ErrorCode.INVALID_ARGUMENT,
            f"{what} input is not valid JSON.",
            hint="See docs/CLI.md for the expected schema.",
        ) from None


def _cmd_verify(args):
    # Parse and shape-check the input file BEFORE opening the workspace,
    # so malformed JSON has no side effects.
    payload = _load_json_file(args.input, what="verify")
    if isinstance(payload, dict) and "claims" in payload:
        claims = payload["claims"]
    elif isinstance(payload, list):
        claims = payload
    else:
        raise DocintError(
            ErrorCode.INVALID_ARGUMENT,
            "verify input must be an object with a 'claims' array (or a bare array).",
        )
    with _open_workspace(args) as ws:
        data = verify_citations(ws, claims)
    summary = data["summary"]
    if summary["all_verified"]:
        return 0, data, None, True
    error = {
        "code": "CITATION_UNVERIFIED",
        "message": f"{summary['unverified']} of {summary['total']} citation(s) unverified.",
        "retryable": False,
    }
    return 3, data, error, False


def _resolve_out_path(args, workspace_root: Path) -> Path | None:
    """Confine --out to the cwd or the workspace; refuse silent overwrites."""
    if not args.out:
        return None
    candidate = Path(args.out).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    candidate = candidate.resolve()
    allowed_roots = [Path.cwd().resolve(), workspace_root.resolve()]
    if not any(candidate == root or candidate.is_relative_to(root) for root in allowed_roots):
        raise DocintError(
            ErrorCode.UNSAFE_PATH,
            "Output path must be inside the current directory or the workspace.",
        )
    if candidate.is_dir():
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "Output path is a directory.")
    if candidate.exists() and not args.force:
        raise DocintError(
            ErrorCode.INVALID_ARGUMENT, "Output file already exists (use --force to overwrite)."
        )
    if not candidate.parent.exists():
        raise DocintError(ErrorCode.INVALID_ARGUMENT, "Output directory does not exist.")
    return candidate


def _cmd_report(args):
    # Structural validation and --out confinement happen BEFORE opening
    # the workspace, so malformed reports have no side effects.
    payload = _load_json_file(args.input, what="report")
    normalised = validate_report_structure(payload)
    workspace_root = resolve_workspace(args.workspace)
    out_path = _resolve_out_path(args, workspace_root)

    with Workspace.open(workspace_root) as ws:
        built = build_report(ws, normalised)
    report_data = built["report"]
    markdown = built["markdown"]
    summary = report_data["summary"]
    data = {**report_data, "format": args.format, "markdown": markdown}

    accepted = summary["all_verified"] or args.allow_unverified
    if not accepted:
        error = {
            "code": "CITATION_UNVERIFIED",
            "message": (
                f"{summary['citations_unverified']} of {summary['citations_total']} "
                "citation(s) unverified; report rejected "
                "(pass --allow-unverified to render with unverified claims marked)."
            ),
            "retryable": False,
        }
        return 3, data, error, False

    if out_path is not None:
        content = (
            markdown
            if args.format == "md"
            else json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        )
        out_path.write_text(content, encoding="utf-8")
        data["written_to"] = str(out_path)
    return 0, data, None, True


_HANDLERS = {
    "doctor": _cmd_doctor,
    "ingest": _cmd_ingest,
    "list": _cmd_list,
    "remove": _cmd_remove,
    "purge": _cmd_purge,
    "search": _cmd_search,
    "passage": _cmd_passage,
    "compare": _cmd_compare,
    "verify": _cmd_verify,
    "report": _cmd_report,
}


def main(argv: list[str] | None = None) -> int:
    start = time.perf_counter()
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse help (0) or JSON usage error (2, already emitted)
        return int(exc.code or 0)

    def elapsed() -> int:
        return round((time.perf_counter() - start) * 1000)

    command = getattr(args, "command", None)
    if command not in _HANDLERS:
        error = {
            "code": "INVALID_ARGUMENT",
            "message": f"a command is required: {', '.join(COMMANDS)}",
            "retryable": False,
        }
        _emit(
            _envelope("docint", ok=False, error=error, elapsed_ms=elapsed()),
            stderr_line=f"docint: INVALID_ARGUMENT: {error['message']}",
        )
        return 2

    if command != "doctor":
        dependency = dependency_status()
        failed = next((c for c in dependency["checks"] if not c["ok"]), None)
        if failed is not None:
            code = "DEPENDENCY_MISSING"
            if failed["name"] == "python":
                code = "PYTHON_UNSUPPORTED"
            elif failed["name"] == "fts5":
                code = "FTS5_UNAVAILABLE"
            elif failed["name"] == "pypdf":
                code = "DEPENDENCY_MISSING"
            error = {
                "code": code,
                "message": failed["detail"],
                "retryable": False,
            }
            _emit(
                _envelope(command, ok=False, error=error, elapsed_ms=elapsed()),
                stderr_line=f"docint: {code}: {failed['detail']}",
            )
            return 4

    try:
        exit_code, data, error, ok = _HANDLERS[command](args)
    except DocintError as exc:
        _emit(
            _envelope(command, ok=False, error=exc.to_dict(), elapsed_ms=elapsed()),
            stderr_line=f"docint: {exc.code.value}: {exc.message}",
        )
        return exc.exit_code
    except Exception:  # noqa: BLE001 - CLI contract: always one JSON envelope
        error = {"code": "INTERNAL", "message": "Unexpected internal failure.", "retryable": False}
        _emit(
            _envelope(command, ok=False, error=error, elapsed_ms=elapsed()),
            stderr_line="docint: INTERNAL: Unexpected internal failure.",
        )
        return 5

    stderr_line = f"docint: {error['code']}: {error['message']}" if error else None
    _emit(
        _envelope(command, ok=ok, data=data, error=error, elapsed_ms=elapsed()),
        stderr_line=stderr_line,
    )
    return exit_code
