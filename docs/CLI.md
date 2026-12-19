# docint CLI (M1 step 4)

Stateless, local-first command-line interface for the Document
Intelligence Agent. Every invocation prints exactly one JSON envelope
to **stdout**; diagnostics and human-readable errors go to **stderr**.
No network calls are made. Retrieval (`search`) is **lexical** BM25
over SQLite FTS5 — it is not semantic search: paraphrases sharing no
vocabulary with the documents will miss unless the calling agent also
supplies synonym queries (repeat `--query` 2–4 times; results fuse by
reciprocal-rank). This step ships `doctor`, `ingest`, `list`,
`remove`, `purge`, `search`, `passage`.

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

### `search --query Q [--query Q2 ...] [--docs ID,ID] [--top-k N] [--per-doc-max N]`

BM25 lexical search over the shared collection index (deterministic
ordering: fused rank, then doc/page/chunk). Each result carries
`doc_id`, `doc_name`, `page`, `page_label`, `chunk_id`, fused `score`,
raw `bm25`, IDF-weighted term `coverage`, `matched_terms`, chunk
`text`, and advisory injection `flags`.

The `evidence` block (`none`/`weak`/`partial`/`strong`) is **advisory
only** — it summarises lexical coverage, terms absent from every
indexed document (`unmatched_terms`), and top-2 margin. It is not
proof that a passage answers a question; the calling agent must map
each cited passage to the part of the question it supports and list
unsupported parts as gaps. No results is a successful response
(exit 0) with `evidence.level == "none"`, so the agent can abstain.

```bash
docint --workspace ./.docint search --query "payment terms net" --query "invoice due days"
docint --workspace ./.docint search --query "terminate written notice" --top-k 5 --per-doc-max 2
```

### `passage --doc DOC_ID --pages SPEC [--max-chars N]`

Returns the exact stored page text for one document and page range
(e.g. `--pages 1-3,5`), for summarisation/extraction workflows.
Pages beyond the document are reported in `missing_pages`; an unknown
document is `UNKNOWN_DOC` (exit 3).

```bash
docint --workspace ./.docint passage --doc 1a628c873da4a001 --pages 1-3
```

## Evaluation

`eval/evaluate_search.py` builds a deterministic 3-document corpus,
ingests it into a temporary workspace, and scores search against
`eval/qa.jsonl` (positives, agent-expanded paraphrases, one
deliberately unexpanded paraphrase, and negatives):

```bash
python eval/evaluate_search.py            # JSON report on stdout
```

Current M2 baseline @k=5: answerable recall@k 0.875 / MRR 0.875
(positives and expanded paraphrases 1.0; unexpanded paraphrase 0.0 —
the lexical limit), negative abstention 3/4 (the "colour" trap
grades `partial` with the unmatched term named). Read these as
lexical-retrieval numbers, not answer correctness.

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
