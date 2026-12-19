# docint CLI (M1 step 4)

Stateless, local-first command-line interface for the Document
Intelligence Agent (engine version 2.0.0). Every invocation prints exactly one JSON envelope
to **stdout**; diagnostics and human-readable errors go to **stderr**.
The shipped code contains no network modules or network calls (enforced by
build-time static policy and tests, not an OS-level network sandbox). Retrieval (`search`) is **lexical** BM25
over SQLite FTS5 — it is not semantic search: paraphrases sharing no
vocabulary with the documents will miss unless the calling agent also
supplies synonym queries (repeat `--query` 2–4 times; results fuse by
reciprocal-rank). This step ships `doctor`, `ingest`, `list`,
`remove`, `purge`, `search`, `passage`, `compare`, `verify`, `report`.

## Installation

Requires Python 3.11 or 3.12 (the tested range). The agent distribution depends on
`packaging>=24` (PEP 440 version parsing) and `pypdf>=7.4.1,<8` plus SQLite FTS5
(everything else is the standard library). For reproducible installation, use the
CI-validated pins `packaging==26.4` and `pypdf==7.4.1`:

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   Unix/macOS: source .venv/bin/activate
pip install "packaging==26.4" "pypdf==7.4.1" .   # agent only, exact CI-validated pins
pip install -e ".[dev]"                          # + tests/lint and the legacy v1 stack (dev branch)
```

Run it either way:

```bash
python -m docint doctor --selftest
docint doctor --selftest        # console script, when installed
```

## Dependency lock verification

The repository lock is `dependency-lock.json`. It records Python
3.11/3.12 support, the exact runtime `packaging==26.4` and `pypdf==7.4.1`,
the declared ranges `packaging>=24` and `pypdf>=7.4.1,<8`, and the
SQLite-FTS5 requirement. Verify consistency with:

```bash
python scripts/verify_lock.py
```

This is a drift/consistency check only. It does not download or inspect
package wheels and provides no wheel-hash or signature verification; there
are no wheel hashes in the lock. Use a hash-pinned requirements file with
pip `--require-hashes` if cryptographic package-hash verification is required.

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

### `compare --docs ID,ID [--query Q ...] [--top-k N]`

Aligns the same BM25 search independently against each of two or more
documents (exact page references preserved) and extracts numeric
facts (amounts, percentages, durations, dates) from the retrieved
passages only:

- `differing_values` — a fact type's values differ across documents.
  This is a **candidate** disagreement for the agent to judge in
  context, **not a proven contradiction**.
- `shared_values` — an identical fact value appears in ≥2 documents.
- `insufficient_evidence` — some document has no *sufficiently
  relevant* passage: per-document gate requires partial/strong
  evidence and ≥0.34 IDF-weighted top-passage coverage (the evidence
  module's weak/partial boundary), so a single generic/stem-colliding
  term match (e.g. `coding`→"ZIP code") does not count as retrieved.
  Facts are extracted only from ≥0.34-coverage passages. Gate details
  are in `by_doc[*].sufficiency`; weak results stay visible, never
  silently discarded, and absence is never invented as contradiction.
- `retrieved_no_shared_facts` — passages on both sides, no comparable
  numeric facts.

```bash
docint --workspace ./.docint compare --docs aaaa0000aaaa0000,bbbb1111bbbb1111 \
  --query "payment terms net days invoice"
```

### `verify --input FILE`

Strictly verifies verbatim citations. Input JSON:
`{"claims": [{"doc": "<id-or-name>", "page": 2, "quote": "..."}]}`
(a bare array is also accepted). Per claim the status is `exact`,
`normalized` (NFKC/whitespace/punctuation-normalised substring —
reported distinctly), `wrong_page` (fails, with `correct_page`),
`partial_match` (altered quotation, ≥80% token containment — fails),
`not_found` (fabricated or wrong document — fails), `unknown_doc`,
or `invalid_claim`. Only `exact`/`normalized` count as verified;
exit 0 iff every claim verifies, else exit 3 with
`CITATION_UNVERIFIED` and all per-claim results in `data`. Malformed
JSON/shape is exit 2 and is detected before the workspace is opened.

```bash
docint --workspace ./.docint verify --input claims.json
```

### `report --input FILE [--format json|md] [--out FILE] [--force] [--allow-unverified]`

Validates an **agent-authored** report (the host agent authors findings
from `search`/`compare` output; docint does not invent conclusions),
**re-verifies every quoted citation** against the workspace, and
renders JSON and/or Markdown in which verified facts, candidate
disagreements, missing evidence (`gaps`, `not_found` findings) and
unverified claims are visibly distinct. Insufficient evidence is
never silently converted into a conclusion.

Report schema (strict — unknown keys, duplicate finding IDs, and bad
statuses are rejected; factual findings require citations,
`conflicting` requires ≥2, each conflict ≥2 positions):

```json
{"title": "...", "question": "...",
 "findings": [{"id": "F1", "statement": "...", "status": "supported",
               "citations": [{"doc": "<id-or-name>", "page": 2, "quote": "verbatim"}]}],
 "conflicts": [{"topic": "...", "positions": [
   {"doc": "...", "page": 1, "quote": "...", "claim": "..."}]}],
 "gaps": ["what was not found"]}
```

Behaviour: structural problems → exit 2 `INVALID_ARGUMENT` (detected
before the workspace is opened). Any citation failing strict
verification → exit 3 `CITATION_UNVERIFIED` with the rendered report
in `data` showing per-citation status — unless `--allow-unverified`
renders it anyway with unverified claims visibly marked. `--out`
writes the rendered report only on acceptance, confined to the
current directory or the workspace, refusing to overwrite without
`--force`.

```bash
docint --workspace ./.docint report --input report.json --format md --out report.md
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

`eval/evaluate_compare_verify.py` scores the M2 compare/verify/report
cases (`eval/verify_cases.json`, `eval/compare_cases.json`,
`eval/report_cases.json`): verification status accuracy 7/7,
comparison-status accuracy 4/4, and report accept/reject accuracy 4/4
on the designed synthetic cases (exact, normalized, wrong-page,
altered-amount, fabricated, wrong-document, unknown-document;
differing/insufficient/no-shared-facts comparisons; valid,
fabricated-citation, wrong-page-citation and missing-citation reports).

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

The legacy FastAPI v1 implementation remains preserved on `main`; its
suite still runs on this branch via the `dev` extra. Golden parity
fixtures for the ported cleaning/chunking live in
`tests/golden/legacy_golden.json`.
