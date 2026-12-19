# docint CLI (M1 step 4)

Stateless, local-first command-line interface for the Document
Intelligence Agent. Every invocation prints exactly one JSON envelope
to **stdout**; diagnostics and human-readable errors go to **stderr**.
No network calls are made. Retrieval (search) is lexical (BM25 over
SQLite FTS5) — it is not semantic search — and arrives in a later
milestone; this step ships `doctor`, `ingest`, `list`, `remove`, `purge`.

## Installation

Requires Python ≥ 3.10. The agent distribution depends only on `pypdf`
(everything else is the standard library):

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   Unix/macOS: source .venv/bin/activate
pip install .            # agent only (pypdf)
pip install -e ".[dev]"  # + tests/lint and the legacy v1 stack (dev branch)
```

Run it either way:

```bash
python -m docint doctor --selftest
docint doctor --selftest        # console script, when installed
```

## Envelope and exit codes

Success:

```json
{"ok": true, "schema": "docint/1", "command": "list",
 "data": {...}, "warnings": [], "elapsed_ms": 12}
```

Failure:

```json
{"ok": false, "schema": "docint/1", "command": "remove",
 "error": {"code": "UNKNOWN_DOC", "message": "...", "retryable": false},
 "warnings": [], "elapsed_ms": 3}
```

| Exit | Meaning |
|---|---|
| 0 | success (for `doctor`: all checks passed) |
| 2 | bad arguments (`INVALID_ARGUMENT`) |
| 3 | data/user error (missing file, not a PDF, unknown document, …) |
| 4 | environment (`WORKSPACE_ERROR`, `DEPENDENCY_MISSING`, `FTS5_UNAVAILABLE`, `SCHEMA_MISMATCH`) |
| 5 | internal (`INTERNAL`) |

Notes on the contract:

- Partial `ingest`/`remove` failures return `ok: false`, exit 3, the
  per-item results in `data`, and the first failure in `error`.
- `doctor` is the exception: envelope `ok` mirrors workspace health
  (`data.ok`), exit is 0/4 accordingly, and full `data.checks` are
  always present.
- Arguments are validated **before** the workspace is opened, so
  invalid calls create nothing.

## Global flags

Must come before the command (also accepted after it):

| Flag | Default | Meaning |
|---|---|---|
| `--workspace DIR` | `./.docint` | workspace directory (SQLite store). Relative paths resolve against the current directory, so the CLI works from any cwd |
| `--collection NAME` | `default` | collection used by `ingest` (target) and `list` (filter) |

Workspace safety: the filesystem root and your home directory are
refused, as are symlinked workspace paths. Documents are stored by
content hash (16-hex ID), extracted text lives only inside the
workspace, and the workspace writes a self-ignoring `.gitignore`.

## Commands

### `doctor [--selftest]`

Reports Python/pypdf/SQLite/FTS5/workspace health. `--selftest` also
ingests a built-in sample PDF end-to-end in a temporary workspace.

```json
{"ok": true, "schema": "docint/1", "command": "doctor",
 "data": {"ok": true, "checks": [{"name": "fts5", "ok": true, "detail": "FTS5 available"}], "...": "..."},
 "warnings": [], "elapsed_ms": 42}
```

### `ingest PATH... [--follow-symlinks]`

Ingests each PDF into the selected collection. Re-ingesting identical
bytes is idempotent (`"status": "duplicate"`). Scanned/encrypted/
malformed/oversized files fail per-file with a stable error code and
store nothing; the batch continues.

Security behaviour: symlinked inputs are refused unless
`--follow-symlinks`; files are read TOCTOU-safely (`O_NOFOLLOW` on
POSIX) with a size cap; extraction runs in an isolated child process
with a timeout (POSIX also gets CPU/memory rlimits; Windows enforces
byte/page caps + timeout — no hard memory cap is claimed there).

```bash
docint --workspace ./.docint ingest reports/q3.pdf reports/q4.pdf
# {"ok": true, ..., "data": {"collection": "default",
#  "results": [{"path": "q3.pdf", "status": "indexed", "doc_id": "1a628c873da4a001",
#               "pages": 12, "chunks": 31, "empty_pages": []}],
#  "counts": {"documents": 2, "chunks": 58, "collections": 1}}}
```

### `list [--doc DOC_ID]`

Lists documents in the selected collection, or shows one document.

### `remove DOC_ID...`

Removes documents by 16-hex content-hash ID. Unknown IDs are reported
in `data.missing` with exit 3; malformed IDs are exit 2 before the
workspace is touched.

### `purge --all`

Deletes every document/page/chunk/collection row from the selected
workspace (schema kept). Refuses to run without `--all`.

## Examples (session)

```powershell
# PowerShell (Windows)
.venv\Scripts\docint --workspace .\.docint doctor --selftest
.venv\Scripts\docint --workspace .\.docint ingest .\contract.pdf
.venv\Scripts\docint --workspace .\.docint list
.venv\Scripts\docint --workspace .\.docint remove 1a628c873da4a001
.venv\Scripts\docint --workspace .\.docint purge --all
```

```bash
# bash (Unix/macOS)
.venv/bin/docint --workspace ./.docint doctor --selftest
.venv/bin/docint --workspace ./.docint ingest ./contract.pdf
.venv/bin/docint --workspace ./.docint list
```

## Development

```bash
pip install -e ".[dev]"
pytest -q
ruff check src tests && ruff format --check src tests
```

The legacy FastAPI v1 implementation remains preserved on `main` and
the annotated tag `v1.0.0-portfolio`; its suite still runs on this
branch via the `dev` extra. Golden parity fixtures for the ported
cleaning/chunking live in `tests/golden/legacy_golden.json`.
