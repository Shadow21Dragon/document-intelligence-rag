"""Stateless JSON CLI (M1 step 4): doctor / ingest / list / remove / purge.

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

from .doctor import run_doctor
from .errors import DocintError, ErrorCode
from .ingest import ingest_paths
from .safety import Limits, resolve_workspace, validate_collection, validate_doc_id
from .store import Workspace

SCHEMA = "docint/1"
COMMANDS = ("doctor", "ingest", "list", "remove", "purge")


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


_HANDLERS = {
    "doctor": _cmd_doctor,
    "ingest": _cmd_ingest,
    "list": _cmd_list,
    "remove": _cmd_remove,
    "purge": _cmd_purge,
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
